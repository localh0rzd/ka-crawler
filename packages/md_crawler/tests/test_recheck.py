"""Hearted Threads: one recheck pass over a fake mydealz, a state DB and a fake Telegram,
asserting which Posts are edited, marked or replied to (spec stories 32-39)."""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import replace
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from tgpost import Poster, PostStore
from tgpost.testing import TOKEN, FakeClock, FakeTelegram, TgRequest
from watchconfig import MatchRule

from md_crawler.config import Config, Watch
from md_crawler.cycle import RECHECK_LIMIT, backoff_delay, MdState, RecheckReport, run_cycle, run_recheck
from md_crawler.posting import post_key
from md_crawler.store import Store
from md_crawler.testing import CHAT, FakeMydealz, thread_json

HOUR = 3600.0
DAY = 86400.0
ADMIN = 99
EXPIRED = "❌ Abgelaufen"
GONE = "❌ Gelöscht"
AVAILABLE_AGAIN = "✅ wieder verfügbar"
GONE_NOTICE = "❌ Nicht mehr verfügbar"


class Wall:
    """The wall clock the recheck schedule runs on (epoch seconds)."""

    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "state.db")


@pytest.fixture
def wall() -> Wall:
    return Wall()


def config(*, recheck_interval: float = HOUR, expired_watch_days: float = 30.0,
           match: MatchRule | None = None) -> Config:
    return Config((Watch("all", CHAT, match or MatchRule(), True),),
                  recheck_interval=recheck_interval, expired_watch_days=expired_watch_days,
                  admin_chat_id=ADMIN)


def post_threads(site: FakeMydealz, store: Store, poster: Poster, cfg: Config, *ids: int,
                 heart: bool = True, **over: Any) -> None:
    """Post these Threads (backfill) and heart their Posts."""
    site.threads = [thread_json(i, **over) for i in ids]
    run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep)
    site.requests.clear()  # the tests count only the re-check requests
    if heart:
        for i in ids:
            store.on_hearted(post_key("all", str(i)), True)


def recheck(site: FakeMydealz, store: Store, poster: Poster, cfg: Config, wall: Wall,
            state: MdState | None = None) -> RecheckReport:
    return run_recheck(cfg, store, site.client, poster=poster, now=wall,
                       sleep=FakeClock().sleep, state=state)


def after(tg: FakeTelegram, n: int) -> list[TgRequest]:
    return tg.sent[n:]


def body(req: TgRequest) -> dict[str, Any]:
    assert req.json is not None
    return dict(req.json)


def caption(req: TgRequest) -> str:
    return str(body(req)["caption"])


# ---- a change edits the Post -------------------------------------------------------------------


def test_a_changed_title_and_price_edit_the_caption_in_place(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    site.threads[0].update(title="Neuer Titel", price=9.99)
    report = recheck(site, store, poster, cfg, wall)
    edit, notice = after(tg, n)
    assert edit.method == "editMessageCaption"
    assert caption(edit).startswith("Neuer Titel\n9,99 €") and report.checked == 1
    assert body(notice)["text"] == "Neuer Titel\n💶 19,99 € → 9,99 €"  # the price is told
    assert len(site.thread_requests) == 1


def test_nothing_is_edited_when_the_realistic_thread_page_is_unchanged(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    # the page has no `mainGroup` (as on the live site): the group must survive the re-check
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    report = recheck(site, store, poster, cfg, wall)
    assert report.checked == 1 and after(tg, n) == []


def test_a_page_without_any_default_group_keeps_the_group_of_the_list_page(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    page = thread_json(1)
    del page["mainGroup"]
    site.thread_data["1"] = page  # neither `mainGroup` nor `groups`
    recheck(site, store, poster, cfg, wall)
    assert after(tg, n) == []


def test_a_temperature_change_alone_edits_the_caption(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    site.threads[0]["temperature"] = 250
    recheck(site, store, poster, cfg, wall)
    [edit] = after(tg, n)
    assert edit.method == "editMessageCaption" and "Temperatur: 250°" in caption(edit)


def test_a_changed_voucher_code_edits_the_caption(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    site.threads[0]["voucherCode"] = "SPAR10"
    recheck(site, store, poster, cfg, wall)
    [edit] = after(tg, n)
    assert "Gutscheincode: SPAR10" in caption(edit)


def test_a_changed_description_edits_the_body_message(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    site.descriptions["1"] = "<p>Alt</p>"
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    site.descriptions["1"] = "<p>Neu und besser</p>"
    recheck(site, store, poster, cfg, wall)
    [edit] = after(tg, n)
    assert edit.method == "editMessageText" and body(edit)["text"] == "Neu und besser"


def test_a_changed_image_replaces_the_photo(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    site.threads[0]["mainImage"] = {"path": "threads/raw/zzz99", "name": "1_2", "ext": "raw"}
    recheck(site, store, poster, cfg, wall)
    assert [r.method for r in after(tg, n)] == ["editMessageMedia"]


def test_nothing_is_edited_when_nothing_changed(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    site.descriptions["1"] = "<p>Text</p>"
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    report = recheck(site, store, poster, cfg, wall)
    assert after(tg, n) == [] and report.checked == 1 and len(site.thread_requests) == 1


def test_a_hearted_thread_is_never_deleted_for_no_longer_matching_its_watch(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config(match=MatchRule(any=("deal",)))
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    site.threads[0]["title"] = "Etwas ganz anderes"
    recheck(site, store, poster, cfg, wall)
    assert [r.method for r in after(tg, n)] == ["editMessageCaption"]
    assert "Etwas ganz anderes" in caption(after(tg, n)[0])


# ---- schedule: interval, hearts, per-cycle limit -----------------------------------------------


def test_a_hearted_thread_is_rechecked_once_per_recheck_interval(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 1
    wall.advance(HOUR - 1)
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 1
    wall.advance(1)
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 2


def test_the_recheck_interval_is_configurable(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    cfg = config(recheck_interval=600)
    post_threads(site, store, poster, cfg, 1)
    recheck(site, store, poster, cfg, wall)
    wall.advance(600)
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 2


def test_make_rechecks_due_has_a_recently_checked_thread_rechecked_but_not_a_stopped_one(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1, 2)
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 2
    store.stop_rechecking("2")
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 2  # not due yet
    store.make_rechecks_due()  # a service start
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 3  # thread 1 only; thread 2 stays stopped
    assert store.due_rechecks(wall.now, HOUR, 10) == []


def test_a_post_that_is_not_hearted_is_never_rechecked(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1, heart=False)
    recheck(site, store, poster, cfg, wall)
    assert site.thread_requests == []


def test_un_hearting_stops_the_recheck_and_hearting_again_resumes_it(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    store.on_hearted(post_key("all", "1"), False)
    recheck(site, store, poster, cfg, wall)
    assert site.thread_requests == []
    store.on_hearted(post_key("all", "1"), True)
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 1


def test_hearts_in_the_message_map_are_picked_up_after_a_restart(
    site: FakeMydealz, tmp_path: Path, tg: FakeTelegram, wall: Wall
):
    # the Poster and the Source share one state file, as under the Orchestrator
    db = sqlite3.connect(tmp_path / "state.db")
    clock = FakeClock()
    tg.clock = clock
    poster = Poster(tg.client, TOKEN, clock.sleep, clock, PostStore(db), download=tg.download)
    store = Store(tmp_path / "state.db")
    cfg = config()
    post_threads(site, store, poster, cfg, 1, heart=False)
    first = poster.store.messages(post_key("all", "1"))[0]
    tg.heart(first.chat_id, first.message_id)
    poster.poll_reactions()  # read by the Orchestrator while the Source was not running
    store.resync_hearts()
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 1
    tg.heart(first.chat_id, first.message_id, on=False)
    poster.poll_reactions()
    store.resync_hearts()
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 1
    db.close()


def test_no_more_than_the_per_cycle_limit_are_rechecked_and_the_rest_follow_next_cycles(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    cfg = config()
    ids = list(range(1, 2 * RECHECK_LIMIT + 2))  # limit * 2 + 1 Threads
    post_threads(site, store, poster, cfg, *ids)
    seen: list[str] = []
    for _ in range(3):
        before = len(site.thread_requests)
        report = recheck(site, store, poster, cfg, wall)
        new = site.thread_requests[before:]
        assert len(new) == report.checked <= RECHECK_LIMIT
        seen += [r.url.path.rsplit("-", 1)[1] for r in new]
    assert sorted(seen, key=int) == [str(i) for i in ids]  # each exactly once
    before = len(site.thread_requests)
    recheck(site, store, poster, cfg, wall)  # all done, none due yet
    assert len(site.thread_requests) == before


def test_rechecks_are_preceded_by_a_polite_delay(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1, 2)
    clock = FakeClock()
    run_recheck(cfg, store, site.client, poster=poster, now=wall, sleep=clock.sleep)
    assert len(clock.sleeps) == 2 and all(2.0 <= s <= 5.0 for s in clock.sleeps)


# ---- expired, reactivated, expired too long ----------------------------------------------------


def test_an_expired_thread_gets_the_prefix_and_is_still_rechecked(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    site.threads[0]["isExpired"] = True
    recheck(site, store, poster, cfg, wall)
    edit, notice = after(tg, n)
    assert caption(edit).startswith(f"{EXPIRED}\nEin Deal\n")
    assert body(notice)["text"] == f"Ein Deal\n{EXPIRED}"
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 2 and len(after(tg, n)) == 2  # checked, nothing new


def test_the_expired_prefix_goes_on_a_text_only_post_too(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1, mainImage=None)
    n = len(tg.sent)
    site.threads[0]["isExpired"] = True
    recheck(site, store, poster, cfg, wall)
    edit, _notice = after(tg, n)
    assert edit.method == "editMessageText" and body(edit)["text"].startswith(f"{EXPIRED}\n")


def test_a_real_expired_thread_page_marks_the_post_expired(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall,
    fixture_text: Callable[[str], str],
):
    # live Thread 1500000 (a Deal that has long expired), 2026-12-04
    cfg = config()
    post_threads(site, store, poster, cfg, 1500000, title="ASUS ROG STRIX-RX560-O4G-GAMING")
    n = len(tg.sent)
    site.thread_body = fixture_text("thread_expired.html")
    recheck(site, store, poster, cfg, wall)
    # the real page has another image (so the media is replaced, caption included) and a
    # description the stub Post lacked (so it is sent as a new message)
    edit = next(c for c in after(tg, n) if c.method == "editMessageMedia")
    print([(c.method, str(c.json or c.fields)[:600]) for c in after(tg, n)])
    text = json.loads(edit.fields["media"])["caption"]
    assert text.startswith(f"{EXPIRED}\nASUS ROG STRIX-RX560-O4G-GAMING Grafikkarte\n")
    assert "Gutscheincode: PSUPERTECH10" in text and "Temperatur: 196°" in text


def test_a_reactivated_thread_loses_the_prefix_and_gets_a_reply_to_its_post(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    site.threads[0]["isExpired"] = True
    recheck(site, store, poster, cfg, wall)
    n = len(tg.sent)
    site.threads[0]["isExpired"] = False
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    edit, reply = after(tg, n)
    assert edit.method == "editMessageCaption" and EXPIRED not in caption(edit)
    assert reply.method == "sendMessage" and body(reply)["text"] == f"Ein Deal\n{AVAILABLE_AGAIN}"
    first = poster.store.messages(post_key("all", "1"))[0]
    assert body(reply)["reply_parameters"] == {"message_id": first.message_id}
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert len(after(tg, n)) == 2  # the reply is sent once


def test_a_thread_that_was_never_expired_gets_no_reactivation_reply(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    recheck(site, store, poster, cfg, wall)
    assert after(tg, n) == []


def test_a_failed_reactivation_reply_is_retried_at_the_next_recheck(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    site.threads[0]["isExpired"] = True
    recheck(site, store, poster, cfg, wall)
    site.threads[0]["isExpired"] = False
    tg.tg_script = lambda r, n: (
        httpx.Response(400, json={"ok": False, "description": "Bad Request: nope"})
        if r.method == "sendMessage" else None)
    wall.advance(HOUR)
    report = recheck(site, store, poster, cfg, wall)
    assert len(report.errors) == 1
    tg.tg_script = lambda r, n: None
    n = len(tg.sent)
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert [body(r).get("text") for r in after(tg, n)] == [f"Ein Deal\n{AVAILABLE_AGAIN}"]


def test_a_thread_expired_for_the_watch_period_is_no_longer_rechecked_and_keeps_its_prefix(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config(expired_watch_days=30)
    post_threads(site, store, poster, cfg, 1)
    site.threads[0]["isExpired"] = True
    recheck(site, store, poster, cfg, wall)  # seen expired now
    n, requests = len(tg.sent), len(site.thread_requests)
    wall.advance(30 * DAY - 1)
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == requests + 1  # still watched
    wall.advance(1)
    recheck(site, store, poster, cfg, wall)
    wall.advance(10 * DAY)
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == requests + 1  # stopped
    [notice] = after(tg, n)  # gone: told once, the prefix stays, untouched
    assert body(notice)["text"] == f"Ein Deal\n{GONE_NOTICE}"
    assert poster.store.messages(post_key("all", "1")) == []  # no longer tracked
    assert store.due_rechecks(wall.now + 99 * DAY, HOUR, 10) == []  # following ended


def test_expired_watch_days_come_from_the_config(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    cfg = config(expired_watch_days=2)
    post_threads(site, store, poster, cfg, 1)
    site.threads[0]["isExpired"] = True
    recheck(site, store, poster, cfg, wall)
    wall.advance(2 * DAY)
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 1


# ---- deleted -----------------------------------------------------------------------------------


def test_a_deleted_thread_is_marked_and_no_longer_rechecked(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    site.deleted.add("1")
    recheck(site, store, poster, cfg, wall)
    notice, edit = after(tg, n)
    assert body(notice)["text"] == f"Ein Deal\n{GONE_NOTICE}"
    assert edit.method == "editMessageCaption" and caption(edit).startswith(f"{GONE}\nEin Deal")
    assert poster.store.messages(post_key("all", "1")) == []  # no longer tracked
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 1 and len(after(tg, n)) == 2


def test_the_real_answer_for_a_deleted_thread_marks_the_post(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall,
    fixture_text: Callable[[str], str],
):
    # live Thread 1500003 (deleted): HTTP 410 with a page that has no Thread, 2026-12-04
    cfg = config()
    post_threads(site, store, poster, cfg, 1500003)
    n = len(tg.sent)
    site.thread_status, site.thread_body = 410, fixture_text("thread_deleted.html")
    report = recheck(site, store, poster, cfg, wall)
    edit = next(r for r in after(tg, n) if r.method == "editMessageCaption")
    assert caption(edit).startswith(GONE) and report.errors == []


def test_a_deleted_thread_that_was_expired_swaps_the_marker(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    site.threads[0]["isExpired"] = True
    recheck(site, store, poster, cfg, wall)
    n = len(tg.sent)
    site.deleted.add("1")
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    _notice, edit = after(tg, n)
    assert caption(edit).startswith(f"{GONE}\nEin Deal") and EXPIRED not in caption(edit)


# ---- failures ----------------------------------------------------------------------------------


def test_a_blocked_thread_page_stops_the_recheck_backs_off_and_warns_the_admin(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1, 2)
    site.thread_status = 429
    state = MdState()
    n = len(tg.sent)
    report = recheck(site, store, poster, cfg, wall, state)
    assert len(site.thread_requests) == 1 and report.retry_after is not None
    assert report.checked == 0  # a blocked page is no check
    [warning] = after(tg, n)
    assert body(warning)["chat_id"] == ADMIN and "block" in body(warning)["text"]
    site.thread_status = 200
    recheck(site, store, poster, cfg, wall, state)
    assert len(site.thread_requests) == 3  # the blocked one was not marked as checked


def test_a_persistent_block_on_thread_pages_backs_off_exponentially_across_cycles(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    site.thread_status = 429
    state = MdState()
    delays = []
    for _ in range(3):  # each cycle: a clean poll (resets the list-page back-off), then re-checks
        run_cycle(cfg, store, site.client, poster=poster, state=state, sleep=FakeClock().sleep)
        delays.append(recheck(site, store, poster, cfg, wall, state).retry_after)
    assert delays == [backoff_delay(n) for n in (1, 2, 3)]
    site.thread_status = 200
    assert recheck(site, store, poster, cfg, wall, state).retry_after is None
    wall.advance(HOUR)
    site.thread_status = 429
    assert recheck(site, store, poster, cfg, wall, state).retry_after == backoff_delay(1)


def test_an_overdue_backlog_is_logged_at_most_hourly(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall,
    caplog: pytest.LogCaptureFixture,
):
    cfg = config()
    post_threads(site, store, poster, cfg, *range(1, 2 * RECHECK_LIMIT + 1))
    state, clock = MdState(), FakeClock()

    def run() -> RecheckReport:
        return run_recheck(cfg, store, site.client, poster=poster, now=wall,
                           sleep=FakeClock().sleep, state=state, clock=clock)

    with caplog.at_level(logging.WARNING, logger="md_crawler.cycle"):
        run()  # the first checks: nothing has a schedule yet
        wall.advance(HOUR)
        run()
        assert not [r for r in caplog.records if "overdue" in r.message]
        wall.advance(HOUR + 1)  # the first batch waited two intervals, not one
        run()
        assert len([r for r in caplog.records if "overdue" in r.message]) == 1
        run()
        wall.advance(10)
        clock.sleep(60)
        run()  # still overdue, but warned a minute ago
        assert len([r for r in caplog.records if "overdue" in r.message]) == 1
        clock.sleep(3601)
        wall.advance(2 * HOUR + 10)  # overdue again
        run()
        assert len([r for r in caplog.records if "overdue" in r.message]) == 2


def test_a_failing_thread_page_is_reported_and_does_not_starve_the_others(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    cfg = config()
    ids = list(range(1, RECHECK_LIMIT + 2))
    post_threads(site, store, poster, cfg, *ids)
    site.thread_errors["1"] = 500
    report = recheck(site, store, poster, cfg, wall)
    assert len(report.errors) == 1 and report.retry_after is None
    before = len(site.thread_requests)
    recheck(site, store, poster, cfg, wall)
    asked = [r.url.path.rsplit("-", 1)[1] for r in site.thread_requests[before:]]
    assert asked == [str(ids[-1])]  # the failed one waits for its next interval


def test_a_thread_page_without_thread_data_is_a_layout_change_warned_to_the_admin(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    site.thread_body = "<html><script>window.__INITIAL_STATE__ = {\"x\": 1};</script></html>"
    report = recheck(site, store, poster, cfg, wall)
    assert len(report.errors) == 1 and "layout" in report.errors[0]
    [warning] = after(tg, n)
    assert body(warning)["chat_id"] == ADMIN


def test_a_failing_edit_is_reported_and_retried_at_the_next_recheck(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    site.threads[0]["title"] = "Neu"
    tg.tg_script = lambda r, n: (
        httpx.Response(400, json={"ok": False, "description": "Bad Request: broken"})
        if r.method == "editMessageCaption" else None)
    report = recheck(site, store, poster, cfg, wall)
    assert len(report.errors) == 1
    tg.tg_script = lambda r, n: None
    n = len(tg.sent)
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert "Neu" in caption(after(tg, n)[0])


def test_a_recheck_without_a_poster_or_hearts_does_nothing(
    site: FakeMydealz, store: Store, wall: Wall
):
    report = run_recheck(config(), store, site.client, poster=None, now=wall,
                         sleep=FakeClock().sleep)
    assert report.checked == 0 and site.requests == []


def test_the_recheck_schedule_survives_a_restart(
    site: FakeMydealz, tmp_path: Path, poster: Poster, wall: Wall
):
    cfg = config()
    first = Store(tmp_path / "state.db")
    post_threads(site, first, poster, cfg, 1)
    recheck(site, first, poster, cfg, wall)
    first.close()
    recheck(site, Store(tmp_path / "state.db"), poster, cfg, wall)
    assert len(site.thread_requests) == 1


# ---- the Thread page is requested directly, never through /share-deal/ -------------------------


def test_a_recheck_requests_the_thread_page_with_the_stored_slug(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1, titleSlug="mein-slug")
    recheck(site, store, poster, cfg, wall)
    assert [r.url.path for r in site.requests] == ["/deals/mein-slug-1"]


def test_a_recheck_without_a_stored_slug_uses_the_placeholder_and_is_not_marked_gone(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    store._db.execute("UPDATE md_threads SET data = json_remove(data, '$.title_slug')")
    store._db.commit()
    assert store.stored_slug("1") is None
    n = len(tg.sent)
    site.threads[0].update(title="Neuer Titel")
    report = recheck(site, store, poster, cfg, wall)
    assert site.thread_requests[0].url.path == "/deals/x-1"  # then 301 to the canonical address
    [edit] = after(tg, n)
    assert edit.method == "editMessageCaption" and caption(edit).startswith("Neuer Titel")
    assert GONE not in caption(edit) and report.checked == 1


def test_the_fake_site_answers_410_for_a_thread_page_without_a_slug(site: FakeMydealz):
    site.threads = [thread_json(1)]
    assert site.client.get("https://www.mydealz.de/deals/1").status_code == 410
    assert site.client.get("https://www.mydealz.de/deals/-1").status_code == 410


def test_the_hearted_threads_of_a_paused_watch_are_still_checked_and_edited(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    """A paused Watch is not in the config; its Hearted Threads are followed all the same."""
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    site.threads[0].update(title="Neuer Titel")
    paused = recheck(site, store, poster, replace(cfg, watches=()), wall)
    assert paused.checked == 1 and len(site.thread_requests) == 1
    assert after(tg, n)[0].method == "editMessageCaption"