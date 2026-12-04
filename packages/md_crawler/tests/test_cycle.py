"""Primary seam: one cycle over a fake mydealz (httpx.MockTransport), a temp state DB and a
fake Telegram, asserting which Posts go out."""

from __future__ import annotations

from pathlib import Path

import logging
import re

import httpx
import pytest
from watchconfig import IncludeExclude, MatchRule, PriceRange
from tgpost import Poster
from tgpost.testing import FakeTelegram

from md_crawler.config import Config, Watch
from md_crawler.cycle import GROUP_CHECK_MIN_THREADS, run_cycle
from md_crawler.store import Store

from md_crawler.testing import CHAT, FakeMydealz, thread_json


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "state.db")


def watch(
    name: str = "all", chat: int = CHAT, *, backfill: bool = False, rules: dict | None = None,
    **match: object,
) -> Watch:
    return Watch(name, chat, MatchRule(**match), backfill, **(rules or {}))  # type: ignore[arg-type]


def cycle(site: FakeMydealz, store: Store, poster: Poster, *watches: Watch):
    return run_cycle(Config(watches or (watch(),)), store, site.client, poster=poster)


def test_a_first_start_records_silently_and_a_later_thread_is_posted(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(2), thread_json(1)]
    cycle(site, store, poster)
    assert tg.sent == []  # silent first start
    site.threads = [thread_json(3), *site.threads]
    cycle(site, store, poster)
    [only] = tg.sent  # only the new Thread
    assert only.media[0]["caption"].endswith("/share-deal/3")


def test_backfill_posts_the_current_matches_on_first_start_oldest_first(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(2, "Zweiter"), thread_json(1, "Erster")]
    cycle(site, store, poster, watch(backfill=True))
    captions = [r.media[0]["caption"] for r in tg.sent]
    assert [c.splitlines()[0] for c in captions] == ["Erster", "Zweiter"]


def test_a_known_thread_is_not_posted_again(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(1)]
    cycle(site, store, poster, watch(backfill=True))
    assert len(tg.sent) == 1
    cycle(site, store, poster, watch(backfill=True))
    cycle(site, store, poster, watch(backfill=True))
    assert len(tg.sent) == 1


def test_known_threads_survive_a_restart(
    site: FakeMydealz, tmp_path: Path, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(1)]
    cycle(site, Store(tmp_path / "s.db"), poster, watch(backfill=True))
    cycle(site, Store(tmp_path / "s.db"), poster, watch(backfill=True))
    assert len(tg.sent) == 1


def test_only_threads_whose_title_matches_are_posted(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    rule = watch(all=("kopfhörer",), any=("sony", "bose"), none=("defekt",))
    site.threads = [thread_json(1, "Sony WH-1000XM5 Kopfhörer"),
                    thread_json(2, "Bose Kopfhörer defekt"),
                    thread_json(3, "Sony Fernseher"),
                    thread_json(4, "Philips Kopfhörer")]
    cycle(site, store, poster, rule)  # first start: silent
    site.threads = [thread_json(10 + i, str(t["title"])) for i, t in enumerate(site.threads)]
    cycle(site, store, poster, rule)
    [only] = tg.sent
    assert only.media[0]["caption"].startswith("Sony WH-1000XM5 Kopfhörer")


def test_regex_matches_the_title_case_insensitively(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    rule = Watch("r", CHAT, MatchRule(regex=re.compile(r"\b(52|54) ?cm\b", re.IGNORECASE)), True)
    site.threads = [thread_json(1, "Rennrad 54 CM"), thread_json(2, "Rennrad 56 cm")]
    cycle(site, store, poster, rule)
    [only] = tg.sent
    assert "Rennrad 54 CM" in only.media[0]["caption"]


def test_a_thread_matching_two_watches_gets_one_post_per_watch(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    a, b = watch("a", 5, backfill=True), watch("b", 6, backfill=True, any=("deal",))
    site.threads = [thread_json(1, "Ein Deal")]
    cycle(site, store, poster, a, b)
    assert sorted(r.chat_id for r in tg.sent) == ["5", "6"]


def test_a_watch_added_later_starts_silently_without_touching_the_others(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    old = watch("old")
    site.threads = [thread_json(1)]
    cycle(site, store, poster, old)  # first start of "old": silent
    new = watch("new", 6)
    site.threads = [thread_json(2), *site.threads]
    cycle(site, store, poster, old, new)
    # "old" posts the new Thread 2; "new" has never run: it records Threads 1 and 2 silently
    assert [r.chat_id for r in tg.sent] == ["5"]


def test_a_post_has_the_main_image_and_the_caption_details(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(
        7, "Kopfhörer", price=19.99, nextBestPrice=29.99, percentage=33,
        shipping={"isFree": False, "price": 4.5}, temperature=142.4, voucherCode="SPAR10",
        merchant={"merchantName": "Amazon"},
        mainGroup={"threadGroupName": "Elektronik", "threadGroupUrlName": "elektronik"},
    )]
    cycle(site, store, poster, watch(backfill=True))
    [req] = tg.sent
    assert req.method == "sendMediaGroup"
    assert tg.image_requests == [
        "https://static.mydealz.de/threads/raw/abc12/7_1/re/1024x1024/qt/60/7_1.jpg"
    ]
    assert req.media[0]["caption"] == (
        "Kopfhörer\n"
        "19,99 € (vorher 29,99 €, -33 %)\n"
        "Versand: 4,50 €\n"
        "Händler: Amazon\n"
        "Temperatur: 142°\n"
        "Gruppe: Elektronik\n"
        "Gutscheincode: SPAR10\n"
        "https://www.mydealz.de/share-deal/7"
    )


def test_a_free_deal_without_old_price_or_voucher_has_a_lean_caption(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(
        8, "Gratis", price=0, nextBestPrice=None, merchant=None, mainGroup=None,
        shipping={"isFree": True, "price": 0}, temperature=-3,
    )]
    cycle(site, store, poster, watch(backfill=True))
    assert tg.sent[0].media[0]["caption"] == (
        "Gratis\nGratis\nVersand: kostenlos\nTemperatur: -3°\nhttps://www.mydealz.de/share-deal/8"
    )


def test_a_thread_without_image_is_posted_as_text_only(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(9, "Frage", mainImage=None, price=None, nextBestPrice=None,
                                merchant=None, type="Discussion", shipping={"isFree": False, "price": None})]
    cycle(site, store, poster, watch(backfill=True, rules={"types": frozenset({"discussion"})}))
    [req] = tg.sent
    assert req.method == "sendMessage"
    assert req.text == "Frage\nTemperatur: 42°\nGruppe: Elektronik\nhttps://www.mydealz.de/share-deal/9"
    assert tg.image_requests == []


def test_a_telegram_failure_is_retried_next_cycle_and_not_recorded(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(1)]
    cycle(site, store, poster, watch())  # silent first start
    site.threads = [thread_json(2), *site.threads]
    tg.tg_script = lambda rec, n: (
        httpx.Response(400, json={"ok": False, "description": "boom"})
        if rec.method == "sendMediaGroup" else None
    )
    report = cycle(site, store, poster, watch())
    assert report.errors and tg.sent == []
    tg.tg_script = lambda rec, n: None
    cycle(site, store, poster, watch())
    assert len(tg.sent) == 1  # the same Thread, now delivered


def test_dry_run_prints_matches_sends_nothing_and_needs_no_seeding(
    site: FakeMydealz, store: Store, tg: FakeTelegram
):
    site.threads = [thread_json(1, "Treffer"), thread_json(2, "Anderes")]
    printed: list[str] = []
    run_cycle(Config((watch(any=("treffer",)),)), store, site.client, poster=None,
              dry_run=True, out=printed.append)
    assert tg.tg_calls == 0
    assert any("MATCH Treffer" in line for line in printed)
    assert not any("Anderes" in line for line in printed)
    assert len(site.requests) == 1


def test_one_cycle_makes_one_request_to_alles(
    site: FakeMydealz, store: Store, poster: Poster
):
    site.threads = [thread_json(1)]
    cycle(site, store, poster)
    assert [str(r.url) for r in site.requests] == ["https://www.mydealz.de/alles"]
    assert "Mozilla" in site.requests[0].headers["user-agent"]


def test_one_failing_post_does_not_block_the_others_in_the_cycle(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(1)]
    cycle(site, store, poster, watch())  # silent first start
    site.threads = [thread_json(4), thread_json(3), thread_json(2), *site.threads]
    tg.tg_script = lambda rec, n: (
        httpx.Response(400, json={"ok": False, "description": "boom"})
        if rec.method == "sendMediaGroup" and "/share-deal/3" in rec.media[0]["caption"]
        else None
    )
    report = cycle(site, store, poster, watch())
    assert len(report.errors) == 1 and report.posted == 2
    assert [r.media[0]["caption"][-1] for r in tg.sent] == ["2", "4"]
    tg.tg_script = lambda rec, n: None
    cycle(site, store, poster, watch())
    assert [r.media[0]["caption"][-1] for r in tg.sent] == ["2", "4", "3"]  # only 3 retried


def test_a_failing_post_does_not_skip_seeding_a_new_watch(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(1)]
    cycle(site, store, poster, watch("old"))
    site.threads = [thread_json(2), *site.threads]
    tg.tg_script = lambda rec, n: httpx.Response(400, json={"ok": False, "description": "boom"})
    cycle(site, store, poster, watch("old"), watch("new"))
    assert store.is_seeded("new")


def test_discussions_are_skipped_by_default_and_watch_filters_pick_the_rest(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [
        thread_json(1, "Frage", type="Discussion", price=None),
        thread_json(2, "Teuer", price=99),
        thread_json(3, "Billig", price=5),
        thread_json(4, "Ohne Preis", price=None, type="Voucher"),
    ]
    cycle(site, store, poster,
          watch("cheap", backfill=True, rules={"price": PriceRange(max=10)}),
          watch("talk", backfill=True, rules={"types": frozenset({"discussion"})}))
    sent = sorted(r.media[0]["caption"].splitlines()[0] if r.media else r.text for r in tg.sent)
    assert sent == ["Billig", "Frage", "Ohne Preis"]


def test_unknown_group_names_are_warned_about_once_after_enough_threads_were_seen(
    site: FakeMydealz, store: Store, poster: Poster, caplog: pytest.LogCaptureFixture
):
    groups = IncludeExclude(include=("Elektronik", "elektornik"), exclude=("gaming",))
    w = watch("g", rules={"groups": groups})
    site.threads = [thread_json(i, mainGroup={"threadGroupName": "E",
                                              "threadGroupUrlName": "elektronik"})
                    for i in range(GROUP_CHECK_MIN_THREADS, 0, -1)]
    with caplog.at_level(logging.WARNING, logger="md_crawler.cycle"):
        cycle(site, store, poster, w)
        cycle(site, store, poster, w)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2  # once each for 'elektornik' and 'gaming'; 'Elektronik' is known
    assert any("'elektornik'" in m for m in warnings) and any("'gaming'" in m for m in warnings)


def test_group_names_are_not_checked_on_a_fresh_install(
    site: FakeMydealz, store: Store, poster: Poster, caplog: pytest.LogCaptureFixture
):
    site.threads = [thread_json(i) for i in range(GROUP_CHECK_MIN_THREADS - 1, 0, -1)]
    with caplog.at_level(logging.WARNING, logger="md_crawler.cycle"):
        cycle(site, store, poster, watch("g", rules={"groups": IncludeExclude(include=("typo",))}))
    assert caplog.records == []
