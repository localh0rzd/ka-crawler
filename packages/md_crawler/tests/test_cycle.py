"""Primary seam: one cycle over a fake mydealz (httpx.MockTransport), a temp state DB and a
fake Telegram, asserting which Posts go out."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import logging
import re

import httpx
import pytest
from watchconfig import IncludeExclude, MatchRule, PriceRange
from tgpost import Poster
from tgpost.testing import FakeClock, FakeTelegram

from md_crawler.config import Config, Watch
from md_crawler.cycle import GROUP_CHECK_MIN_THREADS, MdState, backoff_delay, run_cycle
from md_crawler.store import Store

from md_crawler.testing import CHAT, FakeMydealz, alles_page, thread_json


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "state.db")


def watch(
    name: str = "all", chat: int = CHAT, *, backfill: bool = False, rules: dict | None = None,
    **match: object,
) -> Watch:
    return Watch(name, chat, MatchRule(**match), backfill, **(rules or {}))  # type: ignore[arg-type]


def cycle(site: FakeMydealz, store: Store, poster: Poster, *watches: Watch,
          clock: FakeClock | None = None):
    return run_cycle(Config(watches or (watch(),)), store, site.client, poster=poster,
                     sleep=(clock or FakeClock()).sleep)


def test_a_first_start_records_silently_and_a_later_thread_is_posted(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(2), thread_json(1)]
    cycle(site, store, poster)
    assert tg.sent == []  # silent first start
    site.threads = [thread_json(3), *site.threads]
    cycle(site, store, poster)
    [only] = tg.sent  # only the new Thread
    assert only.media[0]["caption"].endswith("/deals/deal-3-3")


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
        "19,99 € 29,99 € -33 %\n"
        "Versand: 4,50 €\n"
        "Händler: Amazon\n"
        "Temperatur: 142°\n"
        "Gruppe: Elektronik\n"
        "Gutscheincode: SPAR10\n"
        "https://www.mydealz.de/deals/deal-7-7"
    )
    # the Streichpreis is struck through
    assert req.media[0]["caption_entities"] == [
        {"type": "strikethrough", "offset": len("Kopfhörer\n19,99 € "), "length": len("29,99 €")}]


def test_a_free_deal_without_old_price_or_voucher_has_a_lean_caption(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(
        8, "Gratis", price=0, nextBestPrice=None, merchant=None, mainGroup=None,
        shipping={"isFree": True, "price": 0}, temperature=-3,
    )]
    cycle(site, store, poster, watch(backfill=True))
    assert tg.sent[0].media[0]["caption"] == (
        "Gratis\nGratis\nVersand: kostenlos\nTemperatur: -3°\nhttps://www.mydealz.de/deals/deal-8-8"
    )


def test_a_thread_without_image_is_posted_as_text_only(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(9, "Frage", mainImage=None, price=None, nextBestPrice=None,
                                merchant=None, type="Discussion", shipping={"isFree": False, "price": None})]
    cycle(site, store, poster, watch(backfill=True, rules={"types": frozenset({"discussion"})}))
    [req] = tg.sent
    assert req.method == "sendMessage"
    assert req.text == "Frage\nTemperatur: 42°\nGruppe: Elektronik\nhttps://www.mydealz.de/deals/deal-9-9"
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
              dry_run=True, out=printed.append, sleep=FakeClock().sleep)
    assert tg.tg_calls == 0
    assert any("MATCH Treffer" in line for line in printed)
    assert not any("Anderes" in line for line in printed)
    assert len(site.thread_requests) == 2  # the description may hold the match, so it is read


def test_one_cycle_reads_alles_page_1_and_hot_once(
    site: FakeMydealz, store: Store, poster: Poster
):
    site.threads = [thread_json(1)]
    cycle(site, store, poster, watch(**HOT))  # first start: silent, so no Thread page either
    # plus /hot, read because a Watch has min_temperature (the redirect to /trending is followed)
    assert [str(r.url) for r in site.list_requests] == [
        "https://www.mydealz.de/alles", "https://www.mydealz.de/hot"]
    assert "Mozilla" in site.requests[0].headers["user-agent"]


def test_hot_is_not_requested_when_no_watch_has_min_temperature(
    site: FakeMydealz, store: Store, poster: Poster
):
    site.threads = [thread_json(1)]
    clock = FakeClock()
    cycle(site, store, poster, watch(), clock=clock)
    assert [str(r.url) for r in site.list_requests] == ["https://www.mydealz.de/alles"]
    assert clock.sleeps == []  # no polite pause for a /hot read that does not happen


def test_one_failing_post_does_not_block_the_others_in_the_cycle(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(1)]
    cycle(site, store, poster, watch())  # silent first start
    site.threads = [thread_json(4), thread_json(3), thread_json(2), *site.threads]
    tg.tg_script = lambda rec, n: (
        httpx.Response(400, json={"ok": False, "description": "boom"})
        if rec.method == "sendMediaGroup" and "/deals/deal-3-3" in rec.media[0]["caption"]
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
          watch("cheap", backfill=True, price=PriceRange(max=10)),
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


# ---- blocks and layout changes ------------------------------------------------------------

ADMIN = 99


def failing_cycle(site: FakeMydealz, store: Store, poster: Poster, state: MdState, clock: FakeClock,
                  w: Watch | None = None):
    return run_cycle(Config((w or watch(),), admin_chat_id=ADMIN), store, site.client, poster=poster,
                     state=state, clock=clock, sleep=clock.sleep)


def admin_texts(tg: FakeTelegram) -> list[str]:
    return [r.text for r in tg.sent if r.chat_id == ADMIN]


@pytest.mark.parametrize("status", [403, 429])
def test_a_blocked_response_backs_off_and_warns_the_admin_naming_the_source(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, status: int
):
    site.status = status
    state, clock = MdState(), FakeClock()
    report = failing_cycle(site, store, poster, state, clock)
    assert report.retry_after == backoff_delay(1)
    [text] = admin_texts(tg)
    assert "mydealz" in text and "block" in text and str(status) in text


def test_a_challenge_page_is_a_block(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram,
    fixture_text: Callable[[str], str],
):
    site.body = fixture_text("challenge.html")  # derived, see the fixture's comment
    report = failing_cycle(site, store, poster, MdState(), FakeClock())
    assert report.retry_after is not None and len(admin_texts(tg)) == 1


@pytest.mark.parametrize("status", [403, 503])
def test_a_challenge_page_served_with_an_error_status_is_a_block(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram,
    fixture_text: Callable[[str], str], status: int,
):
    site.status, site.body = status, fixture_text("challenge.html")  # derived fixture
    report = failing_cycle(site, store, poster, MdState(), FakeClock())
    assert report.retry_after == backoff_delay(1) and len(admin_texts(tg)) == 1


def test_the_normal_alles_page_is_not_blocked_and_warns_nobody(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram,
    fixture_text: Callable[[str], str],
):
    site.body = fixture_text("alles.html")  # carries a reCAPTCHA sitekey, as every page does
    report = failing_cycle(site, store, poster, MdState(), FakeClock())
    assert report.retry_after is None and not report.layout_changed and report.seen == 30
    assert admin_texts(tg) == []


def test_repeated_blocks_back_off_exponentially_and_warn_at_most_hourly_then_again(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.status = 429
    state, clock = MdState(), FakeClock()
    delays = [failing_cycle(site, store, poster, state, clock).retry_after for _ in range(3)]
    assert delays == [backoff_delay(1), backoff_delay(2), backoff_delay(3)]
    assert len(admin_texts(tg)) == 1
    clock.sleep(3601)
    failing_cycle(site, store, poster, state, clock)
    assert len(admin_texts(tg)) == 2


def test_a_good_page_resets_the_backoff(
    site: FakeMydealz, store: Store, poster: Poster
):
    state, clock = MdState(), FakeClock()
    site.status = 429
    failing_cycle(site, store, poster, state, clock)
    failing_cycle(site, store, poster, state, clock)
    site.status = 200
    site.threads = [thread_json(1)]
    ok = failing_cycle(site, store, poster, state, clock)
    assert ok.retry_after is None and state.failures == 0
    site.status = 429
    assert failing_cycle(site, store, poster, state, clock).retry_after == backoff_delay(1)


def test_a_page_without_threads_is_a_layout_change_warned_hourly_and_not_backed_off(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram,
    fixture_text: Callable[[str], str],
):
    site.body = fixture_text("alles_layout_broken.html")  # derived from alles.html
    state, clock = MdState(), FakeClock()
    first = failing_cycle(site, store, poster, state, clock)
    failing_cycle(site, store, poster, state, clock)
    assert first.layout_changed and first.retry_after is None
    [text] = admin_texts(tg)
    assert "mydealz" in text and "layout" in text
    clock.sleep(3601)
    failing_cycle(site, store, poster, state, clock)
    assert len(admin_texts(tg)) == 2


def test_blocked_and_layout_warnings_are_separate_kinds(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram,
    fixture_text: Callable[[str], str],
):
    state, clock = MdState(), FakeClock()
    site.status = 429
    failing_cycle(site, store, poster, state, clock)
    site.status, site.body = 200, fixture_text("alles_layout_broken.html")
    failing_cycle(site, store, poster, state, clock)
    assert len(admin_texts(tg)) == 2


def test_other_http_errors_are_not_a_block(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.status = 500
    report = failing_cycle(site, store, poster, MdState(), FakeClock())
    assert report.retry_after is None and report.errors
    assert admin_texts(tg) == []


# --- the full description (Thread page) ---

CHANNEL, GROUP = -100500, -100600


def seed(site: FakeMydealz, store: Store, poster: Poster, *watches: Watch) -> None:
    """The silent first start, on a site that already has an older Thread 100."""
    site.threads = [thread_json(100)]
    cycle(site, store, poster, *watches)


def new_thread(site: FakeMydealz, store: Store, poster: Poster, *watches: Watch,
               **description: str) -> None:
    """First start (silent), then one new Thread 1 and a second cycle."""
    seed(site, store, poster, *watches)
    site.threads = [thread_json(1, "Ein Deal")]
    site.descriptions = {"1": description["html"]} if description else {}
    cycle(site, store, poster, *watches)


def test_the_description_is_the_posts_follow_up_message_as_plain_text(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    new_thread(site, store, poster, html="<p>Erste &amp; zweite</p><p>Zeile 1<br>Zeile 2</p>")
    [album, body] = tg.sent
    assert album.method == "sendMediaGroup"
    assert body.method == "sendMessage" and body.text == "Erste & zweite\n\nZeile 1\nZeile 2"
    assert [r.url.path for r in site.thread_requests] == ["/deals/deal-1-1"]
    assert {r.url.host for r in site.requests} == {"www.mydealz.de"}
    assert all("share-deal" not in r.url.path for r in site.requests)


def test_comments_mode_puts_the_description_in_the_discussion_group(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    tg.add_channel(CHANNEL, GROUP)
    poster.discover([CHANNEL])
    new_thread(site, store, poster, watch(chat=CHANNEL), html="Die Beschreibung")
    [album] = [r for r in tg.sent if str(r.chat_id) == str(CHANNEL)]
    assert album.method == "sendMediaGroup"
    [comment] = [r for r in tg.sent if str(r.chat_id) == str(GROUP)]
    assert comment.method == "sendMessage" and comment.text == "Die Beschreibung"
    assert not any(r.method == "sendMessage" and str(r.chat_id) == str(CHANNEL) for r in tg.sent)


def test_a_thread_without_description_is_posted_without_a_body(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    new_thread(site, store, poster)
    assert [r.method for r in tg.sent] == ["sendMediaGroup"]


def test_match_hits_text_that_is_only_in_the_description(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    rule = watch(any=("gutscheincode",))
    seed(site, store, poster, rule)
    site.threads = [thread_json(1, "Ein Deal"), thread_json(2, "Anderer Deal")]
    site.descriptions = {"1": "Mit GUTSCHEINCODE sparen", "2": "nichts"}
    cycle(site, store, poster, rule)
    assert [r.media[0]["caption"].splitlines()[0] for r in tg.sent if r.method == "sendMediaGroup"] == ["Ein Deal"]
    cycle(site, store, poster, rule)  # Thread 2 was recorded as not matching: no new request
    assert len(site.thread_requests) == 2


def test_a_thread_failing_the_price_rule_causes_no_thread_page_request(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    rule = watch(price=PriceRange(max=10))
    seed(site, store, poster, rule)
    site.threads = [thread_json(1, price=19.99), thread_json(2, price=5)]
    cycle(site, store, poster, rule)
    assert [r.url.path for r in site.thread_requests] == ["/deals/deal-2-2"]  # only the cheap one
    assert len(tg.sent) == 1


def test_a_thread_is_fetched_once_per_cycle_however_many_watches_need_it(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    a, b = watch("a", 5, any=("rabatt",)), watch("b", 6, any=("nikolaus",))
    seed(site, store, poster, a, b)
    site.threads = [thread_json(1)]
    site.descriptions = {"1": "Nikolaus Rabatt"}
    cycle(site, store, poster, a, b)
    assert len(site.thread_requests) == 1
    assert sorted(r.chat_id for r in tg.sent if r.method == "sendMediaGroup") == ["5", "6"]


def test_silent_seeding_fetches_no_thread_page(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(1), thread_json(2)]
    cycle(site, store, poster)
    assert site.thread_requests == [] and tg.sent == []


def test_thread_page_requests_are_preceded_by_a_polite_delay(
    site: FakeMydealz, store: Store, poster: Poster
):
    seed(site, store, poster)
    site.threads = [thread_json(1), thread_json(2), thread_json(3), thread_json(100)]
    clock = FakeClock()
    cycle(site, store, poster, clock=clock)
    assert len(clock.sleeps) == 3  # three Thread pages, no /hot (no Watch has min_temperature)
    clock.sleeps.clear()
    site.threads = [thread_json(4), thread_json(5), thread_json(100)]
    cycle(site, store, poster, watch(**WARM), clock=clock)
    assert len(clock.sleeps) == 3  # two Thread pages and /hot and all(2.0 <= s <= 5.0 for s in clock.sleeps)


def test_a_blocked_thread_page_is_retried_next_cycle_stops_the_cycle_and_backs_off(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    state, clock = MdState(), FakeClock()
    config = Config((watch(),), admin_chat_id=ADMIN)

    def run() -> object:
        return run_cycle(config, store, site.client, poster=poster, state=state, clock=clock,
                         sleep=clock.sleep)

    site.threads = [thread_json(100)]
    run()
    site.threads = [thread_json(2), thread_json(1)]
    site.thread_status = 429
    report = run()
    assert report.retry_after == backoff_delay(1)  # type: ignore[attr-defined]
    assert len(site.thread_requests) == 1  # no hammering after the block
    assert [r for r in tg.sent if str(r.chat_id) != str(ADMIN)] == []  # nothing without body
    assert any("block" in t for t in admin_texts(tg))
    report = run()  # still blocked: the back-off grows although /alles itself loaded
    assert report.retry_after == backoff_delay(2)  # type: ignore[attr-defined]
    site.thread_status = 200
    report = run()
    assert report.retry_after is None and state.failures == 0  # type: ignore[attr-defined]
    assert len([r for r in tg.sent if r.method == "sendMediaGroup"]) == 2  # both, oldest first


def test_a_thread_page_error_skips_the_thread_and_retries_it_next_cycle(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    seed(site, store, poster)
    site.threads = [thread_json(1), thread_json(100)]
    site.thread_status = 500
    report = cycle(site, store, poster)
    assert tg.sent == [] and report.retry_after is None and len(report.errors) == 1
    site.thread_status = 200
    cycle(site, store, poster)
    assert len(tg.sent) == 1


def test_a_thread_page_without_a_description_is_a_layout_change_and_warns_the_admin(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    config = Config((watch(),), admin_chat_id=ADMIN)
    clock = FakeClock()
    site.threads = [thread_json(100)]
    run_cycle(config, store, site.client, poster=poster, clock=clock, sleep=clock.sleep)
    site.threads = [thread_json(1)]
    site.thread_body = "<html>ganz anders</html>"
    report = run_cycle(config, store, site.client, poster=poster, clock=clock, sleep=clock.sleep)
    assert [r for r in tg.sent if str(r.chat_id) != str(ADMIN)] == []
    assert len(admin_texts(tg)) == 1 and "description" in admin_texts(tg)[0]
    assert report.retry_after is None and any("layout" in e for e in report.errors)


# --- paging after downtime, and late temperature via /hot ---

HOT = {"rules": {"min_temperature": 100}}
WARM = {"rules": {"min_temperature": -1000}}  # a min_temperature every Thread passes


def page_numbers(site: FakeMydealz) -> list[str]:
    return [r.url.params.get("page", "1") for r in site.requests if r.url.path == "/alles"]


def posted_ids(tg: FakeTelegram) -> list[str]:
    return [r.media[0]["caption"].partition("\n🎯")[0].rsplit("-", 1)[1] for r in tg.sent if r.media]


def test_a_thread_below_min_temperature_is_posted_once_when_it_is_hot_later(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    w = watch(**HOT)
    seed(site, store, poster, w)
    site.threads = [thread_json(1, temperature=10), thread_json(100)]
    cycle(site, store, poster, w)
    assert tg.sent == []  # 10 degrees: not posted
    site.threads = [thread_json(2, temperature=10), thread_json(100)]  # 1 left page 1 of /alles
    site.hot_threads = [thread_json(1, temperature=200)]
    cycle(site, store, poster, w)
    assert posted_ids(tg) == ["1"]
    cycle(site, store, poster, w)  # still hot
    site.hot_threads = [thread_json(1, temperature=300)]
    cycle(site, store, poster, w)
    assert posted_ids(tg) == ["1"]  # once


def test_a_thread_on_alles_page_1_that_cools_down_or_heats_up_is_judged_on_fresh_data(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    w = watch(**HOT)
    seed(site, store, poster, w)
    site.threads = [thread_json(1, temperature=10), thread_json(100)]
    cycle(site, store, poster, w)
    site.threads = [thread_json(1, temperature=150), thread_json(100)]
    cycle(site, store, poster, w)
    assert posted_ids(tg) == ["1"]


def test_a_thread_failing_a_list_rule_is_checked_again_without_a_thread_page_request(
    site: FakeMydealz, store: Store, poster: Poster
):
    w = watch(**HOT)
    seed(site, store, poster, w)
    site.threads = [thread_json(1, temperature=10), thread_json(100)]
    for _ in range(3):
        cycle(site, store, poster, w)
    assert site.thread_requests == []


def test_a_thread_whose_match_rule_failed_is_not_fetched_again(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    w = watch(any=("treffer",))
    seed(site, store, poster, w)
    site.threads = [thread_json(1, "Anderes"), thread_json(100)]
    cycle(site, store, poster, w)
    site.hot_threads = [thread_json(1, "Anderes", temperature=500)]
    cycle(site, store, poster, w)
    assert len(site.thread_requests) == 1 and tg.sent == []


def test_a_thread_seeded_silently_is_not_posted_when_it_shows_up_on_hot_later(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(1, temperature=300)]
    cycle(site, store, poster)  # silent first start
    site.hot_threads = [thread_json(1, temperature=400)]
    cycle(site, store, poster)
    assert tg.sent == []


def test_a_reposted_thread_already_posted_for_a_watch_is_not_posted_again(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    seed(site, store, poster)
    site.threads = [thread_json(1), thread_json(100)]
    cycle(site, store, poster)
    site.threads = [thread_json(1, "Neu hochgeladen"), thread_json(2), thread_json(100)]
    cycle(site, store, poster)
    assert posted_ids(tg) == ["1", "2"]


def test_a_thread_never_seen_before_that_only_hot_shows_is_recorded_silently(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    # a store from before `/hot` was read: the first `/hot` must not flood the chat with old Deals
    seed(site, store, poster)
    site.hot_threads = [thread_json(i, temperature=500) for i in range(500, 510)]
    report = cycle(site, store, poster)
    assert tg.sent == [] and report.posted == 0 and site.thread_requests == []
    site.threads = [thread_json(7), thread_json(100)]  # a new Thread on /alles is posted
    cycle(site, store, poster)
    assert posted_ids(tg) == ["7"]


def test_a_backfill_watch_that_never_ran_posts_hot_threads_too(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(1)]
    site.hot_threads = [thread_json(2, temperature=500)]
    cycle(site, store, poster, watch(backfill=True, **WARM))
    assert sorted(posted_ids(tg)) == ["1", "2"]


def test_a_thread_stored_from_alles_and_hot_later_is_still_posted_by_min_temperature(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    w = watch(**HOT)
    seed(site, store, poster, w)
    site.threads = [thread_json(1, temperature=10), thread_json(100)]
    cycle(site, store, poster, w)  # story 26: stored from /alles, so it is no `/hot` newcomer
    site.threads = [thread_json(2), thread_json(100)]
    site.hot_threads = [thread_json(1, temperature=200)]
    cycle(site, store, poster, w)
    assert posted_ids(tg) == ["1"]


def test_a_thread_on_alles_and_hot_is_evaluated_and_fetched_once(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    seed(site, store, poster)
    site.threads = [thread_json(1), thread_json(100)]
    site.hot_threads = [thread_json(1, temperature=500)]
    cycle(site, store, poster)
    assert posted_ids(tg) == ["1"] and len(site.thread_requests) == 1


def test_a_downtime_gap_pages_down_to_a_known_thread_and_posts_oldest_first(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    seed(site, store, poster)  # knows Thread 100
    site.requests.clear()
    site.threads = [thread_json(10), thread_json(9), thread_json(8)]  # nothing known here
    site.older_pages = [[thread_json(7), thread_json(6), thread_json(100)], [thread_json(5)]]
    cycle(site, store, poster)
    assert page_numbers(site) == ["1", "2"]  # page 2 holds a known Thread: stop
    assert posted_ids(tg) == ["6", "7", "8", "9", "10"]


def test_no_paging_when_page_1_holds_a_known_thread(
    site: FakeMydealz, store: Store, poster: Poster
):
    seed(site, store, poster)
    site.requests.clear()
    site.threads = [thread_json(2), thread_json(100)]
    cycle(site, store, poster)
    assert page_numbers(site) == ["1"]


def test_paging_stops_at_five_pages_and_logs_a_warning(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram,
    caplog: pytest.LogCaptureFixture
):
    seed(site, store, poster)
    site.requests.clear()
    site.threads = [thread_json(50)]
    site.older_pages = [[thread_json(n)] for n in range(49, 40, -1)]  # never reaches Thread 100
    with caplog.at_level(logging.WARNING, logger="md_crawler"):
        cycle(site, store, poster)
    assert page_numbers(site) == ["1", "2", "3", "4", "5"]
    assert any("5 pages" in r.getMessage() and r.levelno == logging.WARNING
               for r in caplog.records)
    assert posted_ids(tg) == ["46", "47", "48", "49", "50"]


def test_a_fresh_install_does_not_page(site: FakeMydealz, store: Store, poster: Poster):
    site.threads = [thread_json(2), thread_json(1)]
    site.older_pages = [[thread_json(0)]]
    cycle(site, store, poster)  # nothing is known yet, and nothing to catch up
    assert page_numbers(site) == ["1"]


def test_extra_pages_and_hot_are_preceded_by_a_polite_delay(
    site: FakeMydealz, store: Store, poster: Poster
):
    seed(site, store, poster)
    site.threads = [thread_json(3)]
    site.older_pages = [[thread_json(2)], [thread_json(100)]]
    clock = FakeClock()
    cycle(site, store, poster, watch(rules={"min_temperature": 1000}), clock=clock)  # no fetches
    assert len(clock.sleeps) == 3  # page 2, page 3, /hot
    assert all(2.0 <= s <= 5.0 for s in clock.sleeps)


def test_a_block_on_an_older_page_backs_off_but_still_handles_what_was_read(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    seed(site, store, poster)
    site.requests.clear()
    site.threads = [thread_json(2), thread_json(1)]
    site.older_status = {2: 429}
    state = MdState()
    report = run_cycle(Config((watch(),)), store, site.client, poster=poster, state=state,
                       sleep=FakeClock().sleep)
    assert report.retry_after == backoff_delay(1)
    assert page_numbers(site) == ["1", "2"]
    assert site.thread_requests == []  # no further requests once blocked
    assert not [r for r in site.requests if r.url.path == "/hot"]


def test_a_failing_hot_page_is_reported_and_the_rest_of_the_cycle_goes_on(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    w = watch(**WARM)
    seed(site, store, poster, w)
    site.threads = [thread_json(1), thread_json(100)]
    site.hot_status = 500
    report = cycle(site, store, poster, w)
    assert report.errors and report.retry_after is None
    assert posted_ids(tg) == ["1"]


def test_a_persistent_block_on_hot_backs_off_exponentially(
    site: FakeMydealz, store: Store, poster: Poster
):
    w = watch(**HOT)
    seed(site, store, poster, w)
    site.hot_status = 429
    state, clock = MdState(), FakeClock()
    delays = [failing_cycle(site, store, poster, state, clock, w).retry_after for _ in range(4)]
    assert delays == [backoff_delay(n) for n in (1, 2, 3, 4)]


def test_a_persistent_block_on_an_older_alles_page_backs_off_exponentially(
    site: FakeMydealz, store: Store, poster: Poster
):
    seed(site, store, poster)
    site.older_status = {2: 429}
    state, clock = MdState(), FakeClock()
    delays = []
    for i in range(3):  # no known Thread on page 1 (only new ones): pages down, blocked
        site.threads = [thread_json(10 * i + 2), thread_json(10 * i + 1)]
        delays.append(failing_cycle(site, store, poster, state, clock).retry_after)
    assert delays == [backoff_delay(n) for n in (1, 2, 3)]


def test_a_block_on_hot_followed_by_a_clean_cycle_starts_over(
    site: FakeMydealz, store: Store, poster: Poster
):
    w = watch(**HOT)
    seed(site, store, poster, w)
    state, clock = MdState(), FakeClock()
    site.hot_status = 429
    failing_cycle(site, store, poster, state, clock, w)
    failing_cycle(site, store, poster, state, clock, w)
    site.hot_status = 200
    assert failing_cycle(site, store, poster, state, clock, w).retry_after is None
    assert state.failures == 0
    site.hot_status = 429
    assert failing_cycle(site, store, poster, state, clock, w).retry_after == backoff_delay(1)


def test_an_expired_thread_that_gets_hot_later_is_not_posted(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    w = watch(**HOT)
    seed(site, store, poster, w)
    site.threads = [thread_json(1, temperature=10), thread_json(100)]
    cycle(site, store, poster, w)
    site.threads = [thread_json(2), thread_json(100)]
    site.hot_threads = [thread_json(1, temperature=300, isExpired=True)]
    cycle(site, store, poster, w)
    assert tg.sent == []
    site.hot_threads = [thread_json(1, temperature=300)]  # reactivated: it counts again
    cycle(site, store, poster, w)
    assert posted_ids(tg) == ["1"]


def test_a_reseeded_watch_records_what_is_online_silently_and_never_reposts(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(1)]
    cycle(site, store, poster, watch(backfill=True))
    assert len(tg.sent) == 1
    site.threads = [thread_json(2), thread_json(1)]
    store.reseed("all")
    state = MdState()
    assert store.is_quiet("all")
    run_cycle(Config((watch(backfill=True),)), store, site.client, poster=poster,
              sleep=FakeClock().sleep, state=state)
    assert len(tg.sent) == 1 and not store.is_quiet("all")  # no backfill after a reseed, and Thread 1 stays posted once
    site.threads = [thread_json(3), *site.threads]
    cycle(site, store, poster, watch(backfill=True))
    [_, new] = tg.sent  # only what appears afterwards
    assert new.media[0]["caption"].endswith("/deals/deal-3-3")


def test_post_current_posts_the_matches_without_a_post_once(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(2), thread_json(1)]
    state = MdState()
    cfg = Config((watch(),))

    def run() -> None:
        run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep, state=state)

    run()
    assert tg.sent == []  # seeded silently
    state.post_current.add("all")
    run()
    assert len(tg.sent) == 2 and not state.post_current
    state.post_current.add("all")  # pressed again
    run()
    assert len(tg.sent) == 2


def test_post_current_stays_pending_after_a_failed_send(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(1)]
    state = MdState()
    cfg = Config((watch(),))
    run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep, state=state)
    state.post_current.add("all")
    tg.tg_script = lambda req, n: httpx.Response(400, json={"ok": False, "description": "no"})
    run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep, state=state)
    assert "all" in state.post_current
    tg.tg_script = lambda req, n: None
    run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep, state=state)
    assert len(tg.sent) == 1 and not state.post_current


class Progress:
    """Records what a pass tells its listener, as tuples."""

    def __init__(self) -> None:
        self.events: list[tuple] = []

    def reading(self, watch: str, page: int | None = None, pages: int | None = None) -> None:
        self.events.append(("reading", watch, page, pages))

    def checking(self, watch: str, done: int, total: int, posted: int) -> None:
        self.events.append(("checking", watch, done, total, posted))

    def finished(self, watch: str, checked: int, posted: int) -> None:
        self.events.append(("finished", watch, checked, posted))

    def interrupted(self, watch: str, done: int, total: int | None, posted: int,
                    reason: str | None) -> None:
        self.events.append(("interrupted", watch, done, total, posted, reason))


def _seeded_and_pending(site: FakeMydealz, store: Store, poster: Poster) -> tuple[Config, MdState]:
    site.threads = [thread_json(2), thread_json(1)]
    state = MdState()
    cfg = Config((watch(),))
    run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep, state=state)
    state.post_current.add("all")
    return cfg, state


def test_post_current_reports_reading_checking_and_the_end(
    site: FakeMydealz, store: Store, poster: Poster
):
    cfg, state = _seeded_and_pending(site, store, poster)
    progress = Progress()
    run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep, state=state,
              progress=progress)
    assert progress.events == [
        ("reading", "all", None, None),
        ("checking", "all", 0, 2, 0), ("checking", "all", 1, 2, 1),
        ("checking", "all", 2, 2, 2), ("finished", "all", 2, 2),
    ]


def test_post_current_counts_only_what_it_posted(
    site: FakeMydealz, store: Store, poster: Poster
):
    cfg, state = _seeded_and_pending(site, store, poster)
    run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep, state=state)
    state.post_current.add("all")  # pressed again
    progress = Progress()
    run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep, state=state,
              progress=progress)
    assert progress.events[-1] == ("finished", "all", 2, 0)


def test_a_failed_send_interrupts_the_post_current_and_the_next_cycle_finishes_it(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    cfg, state = _seeded_and_pending(site, store, poster)
    progress = Progress()
    tg.tg_script = lambda req, n: httpx.Response(400, json={"ok": False, "description": "no"})
    run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep, state=state,
              progress=progress)
    kind, _, done, total, posted, reason = progress.events[-1]
    assert (kind, done, total, posted) == ("interrupted", 2, 2, 0) and "telegram" in reason
    assert "all" in state.post_current
    tg.tg_script = lambda req, n: None
    run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep, state=state,
              progress=progress)
    assert progress.events[-1] == ("finished", "all", 2, 2)


def test_a_block_interrupts_the_post_current_while_reading(
    site: FakeMydealz, store: Store, poster: Poster
):
    cfg, state = _seeded_and_pending(site, store, poster)
    progress = Progress()
    site.status = 429
    run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep, state=state,
              progress=progress)
    [event] = [e for e in progress.events if e[0] == "interrupted"]
    assert event[:5] == ("interrupted", "all", 0, None, 0) and "blocked" in event[5]
    assert "all" in state.post_current


def test_progress_is_not_told_about_a_normal_poll_or_a_dry_run(
    site: FakeMydealz, store: Store, poster: Poster
):
    cfg, state = _seeded_and_pending(site, store, poster)
    progress = Progress()
    state.post_current.clear()
    run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep, state=state,
              progress=progress)
    state.post_current.add("all")
    run_cycle(cfg, Store(":memory:"), site.client, poster=None, dry_run=True,
              sleep=FakeClock().sleep, state=state, progress=progress)
    assert progress.events == [] and "all" in state.post_current


# ---- a cycle cut short by a pending change -------------------------------------------------
def _cut_backfill(site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, state: MdState):
    """A first run with backfill over three Threads, stopped after the first Post (oldest first)."""
    site.threads = [thread_json(3, "Dritter"), thread_json(2, "Zweiter"), thread_json(1, "Erster")]
    report = run_cycle(Config((watch(backfill=True),)), store, site.client, poster=poster,
                       sleep=FakeClock().sleep, state=state, should_stop=lambda: len(tg.sent) >= 1)
    assert report.stopped and posted_ids(tg) == ["1"]
    assert not store.is_seeded("all")


def test_a_cut_backfill_is_not_seeded_and_resumes_without_repeats(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    state = MdState()
    _cut_backfill(site, store, poster, tg, state)
    cycle(site, store, poster, watch(backfill=True))
    assert posted_ids(tg) == ["1", "2", "3"] and store.is_seeded("all")


def test_backfill_switched_off_mid_first_run_records_the_rest_silently(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    _cut_backfill(site, store, poster, tg, MdState())
    cycle(site, store, poster, watch(backfill=False))
    assert posted_ids(tg) == ["1"] and store.is_seeded("all")
    assert store.handled("all", "2") and store.handled("all", "3")


def test_a_filter_changed_mid_backfill_applies_to_the_rest(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    _cut_backfill(site, store, poster, tg, MdState())
    store.reseed("all")  # a fetch key changed: what was posted is kept, the rest is judged anew
    assert not store.is_quiet("all")
    cycle(site, store, poster, watch(backfill=True, any=("Zweiter",)))
    assert posted_ids(tg) == ["1", "2"]  # 3 does not match the new filter, 1 is not posted twice


def test_reseed_of_a_seeded_watch_is_quiet_one_not_yet_seeded_is_not(store: Store):
    store.reseed("fresh")
    assert not store.is_quiet("fresh")
    store.mark_seeded("done")
    store.reseed("done")
    assert store.is_quiet("done")


def test_a_cut_cycle_says_why_and_keeps_the_pass_pending(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(2), thread_json(1)]
    state = MdState()
    cycle(site, store, poster)
    state.post_current.add("all")
    events: list[tuple] = []

    class Progress:
        def reading(self, watch: str, *a: object) -> None: ...
        def checking(self, *a: object) -> None: ...
        def finished(self, *a: object) -> None:
            events.append(("finished", *a))

        def interrupted(self, watch: str, done: int, total: int | None, posted: int,
                        reason: str | None) -> None:
            events.append(("interrupted", reason))

    run_cycle(Config((watch(),)), store, site.client, poster=poster, sleep=FakeClock().sleep,
              state=state, progress=Progress(), should_stop=lambda: True,
              stop_reason=lambda: "settings changed")
    assert events == [("interrupted", "settings changed")] and "all" in state.post_current



def test_price_line_shows_the_streichpreis_struck_through_and_a_zero_as_none():
    from dataclasses import replace

    from md_crawler.parser import parse_threads
    from md_crawler.posting import build_post, price_line
    from tgpost import strike

    [t] = parse_threads(alles_page(thread_json(7, price=19.99, nextBestPrice=29.99, percentage=33)))
    assert price_line(t) == f"19,99 € {strike('29,99 €')} -33 %"
    assert price_line(replace(t, percentage=0)) == f"19,99 € {strike('29,99 €')}"
    assert price_line(replace(t, next_best_price=0)) == "19,99 € -33 %"
    assert price_line(replace(t, next_best_price=None, percentage=0)) == "19,99 €"
    assert price_line(replace(t, price=0, next_best_price=4.49, percentage=0)) == (
        f"Gratis {strike('4,49 €')}")
    assert price_line(replace(t, price=None)) is None
    assert build_post(t, "").caption.split("\n")[1] == price_line(t)
