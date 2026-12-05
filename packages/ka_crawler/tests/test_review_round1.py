"""Review round 1 of the Hearted chat (Kleinanzeigen side)."""

from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from ka_crawler.posting import SOURCE, post_key
from ka_crawler.store import Store
from tgpost.testing import FakeClock

from .test_cycle import json_of
from .test_hearted_by_item import AD, CHAT, Pair
from .test_hearted_copy import HEARTED, CopyScene, to
from .test_update import Scene


def reply_notices(w, n: int = 0) -> list:  # noqa: ANN001
    """The Change notices sent since request `n` (replies written as messages)."""
    return [r for r in w.sent[n:] if r.method == "sendMessage"
            and "reply_parameters" in json_of(r)]


def no_sleep(clock: FakeClock) -> None:
    clock.sleep = lambda s: None  # type: ignore[method-assign]


# ---- 4: the gone notice is told once ------------------------------------------------------
def test_a_failed_marking_of_another_post_does_not_make_the_gone_notice_repeat(
    store: Store, clock: FakeClock
):
    p = Pair(store, clock)
    p.heart("rad")
    p.cycle()
    no_sleep(clock)
    p.w.listing_status[AD] = 404
    n = len(p.w.sent)
    p.w.tg_script = lambda r, k: (
        httpx.Response(500) if r.method == "editMessageCaption" and r.chat_id == CHAT else None)
    p.cycle()
    p.w.tg_script = lambda r, k: None
    p.cycle()
    assert len(reply_notices(p.w, n)) == 1
    assert not store.is_watched(AD)
    assert store.posts.messages(post_key("rad", AD)) == []


def test_a_failed_marking_of_the_notified_post_does_not_make_the_gone_notice_repeat(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, title="Rennrad")
    s.cycle()
    s.watch()
    no_sleep(clock)
    s.w.listing_status[s.ad] = 410
    n = len(s.w.sent)
    s.w.tg_script = lambda r, k: httpx.Response(500) if r.method == "editMessageCaption" else None
    s.cycle()
    assert s.rec().watched  # retried next time
    s.w.tg_script = lambda r, k: None
    s.cycle()
    assert len(reply_notices(s.w, n)) == 1
    assert not s.rec().watched and s.rows() == []


def test_a_failed_marking_of_the_copy_does_not_make_the_gone_notice_repeat(
    store: Store, clock: FakeClock
):
    cs = CopyScene(store, clock, title="Rennrad")
    cs.cycle()
    cs.watch()
    no_sleep(clock)
    cs.w.listing_status[cs.ad] = 410
    n = len(cs.w.sent)
    cs.w.tg_script = lambda r, k: (
        httpx.Response(500) if r.method == "editMessageCaption" and to(r, HEARTED) else None)
    cs.cycle()
    assert cs.store.is_watched(cs.ad)
    cs.w.tg_script = lambda r, k: None
    cs.cycle()
    assert len(reply_notices(cs.w, n)) == 1
    assert not cs.store.is_watched(cs.ad)


def test_a_crash_after_marking_the_copy_does_not_make_the_gone_notice_repeat(
    store: Store, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
):
    from tgpost import HeartedCopies

    cs = CopyScene(store, clock, title="Rennrad")
    cs.cycle()
    cs.watch()
    cs.w.listing_status[cs.ad] = 410
    n = len(cs.w.sent)
    real = HeartedCopies.finish

    def crash(self, item_id, chat_id):  # noqa: ANN001, ANN202
        raise RuntimeError("crash")

    monkeypatch.setattr(HeartedCopies, "finish", crash)
    cs.cycle()  # the crash is caught and logged by the cycle: the item stays followed
    assert cs.store.is_watched(cs.ad)
    monkeypatch.setattr(HeartedCopies, "finish", real)
    cs.cycle()
    assert len(reply_notices(cs.w, n)) == 1
    assert not cs.store.is_watched(cs.ad)
    assert cs.store.posts.copy(SOURCE, cs.ad, HEARTED) is None


def test_the_gone_flag_is_added_to_an_older_state_file(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE ka_hearted (ad_id TEXT PRIMARY KEY)")
    con.execute("INSERT INTO ka_hearted VALUES ('1')")
    con.commit()
    con.close()
    Store(path)
    con = sqlite3.connect(path)
    assert con.execute("SELECT gone_told FROM ka_hearted").fetchall() == [(0,)]


# ---- 10: a gone item's copy that was begun but not sent in full ------------------------------
def test_a_copy_begun_but_not_finished_is_ended_when_the_item_is_gone(
    store: Store, clock: FakeClock
):
    cs = CopyScene(store, clock, title="Rennrad")
    cs.cycle()
    no_sleep(clock)
    cs.w.tg_script = lambda r, k: (
        httpx.Response(500) if r.method == "sendMessage" and to(r, HEARTED) else None)
    cs.heart()
    cs.cycle()  # the copy's album went out, its text did not
    rec = cs.store.posts.copy(SOURCE, cs.ad, HEARTED)
    assert rec is not None and not rec.done
    cs.w.tg_script = lambda r, k: None
    cs.w.listing_status[cs.ad] = 410
    cs.cycle()
    assert cs.store.posts.copy(SOURCE, cs.ad, HEARTED) is None
    assert cs.copy_rows() == []
    assert not cs.store.is_watched(cs.ad)


def test_a_gone_item_with_no_post_in_the_map_is_told_in_the_watchs_chat(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, title="Rennrad")
    s.cycle()
    s.watch()
    store.posts.delete_messages(post_key("rad", s.ad))  # e.g. the Post was deleted for not matching
    s.w.listing_status[s.ad] = 410
    n = len(s.w.sent)
    s.cycle()
    told = [json_of(r) for r in s.w.sent[n:] if r.method == "sendMessage"]
    assert len(told) == 1 and "reply_parameters" not in told[0]
    assert "Rennrad" in told[0]["text"] and to_chat(told[0]) == CHAT
    assert not s.store.is_watched(s.ad)
    s.cycle()
    assert len([r for r in s.w.sent[n:] if r.method == "sendMessage"]) == 1


def test_a_gone_item_whose_watch_is_not_configured_ends_without_a_notice(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, title="Rennrad")
    s.cycle()
    s.watch()
    store.posts.delete_messages(post_key("rad", s.ad))
    s.cfg = replace(s.cfg, searches=())
    s.w.listing_status[s.ad] = 410
    n = len(s.w.sent)
    s.cycle()
    assert [r for r in s.w.sent[n:] if r.method == "sendMessage"] == []
    assert not s.store.is_watched(s.ad)


def to_chat(request: dict) -> int:
    return int(request["chat_id"])


# ---- 5: an item whose original was deleted for not matching still gets its copy ---------------
def test_an_item_whose_original_was_deleted_for_not_matching_gets_its_copy(
    store: Store, clock: FakeClock
):
    cs = CopyScene(store, clock, title="Rennrad", match={"none": ["defekt"]})
    cs.hearted_chat = None  # no Hearted chat yet
    cs.cycle()
    cs.watch()
    cs.set(desc="jetzt defekt")
    cs.cycle()
    assert cs.rows() == [] and cs.store.is_watched(cs.ad)  # the original is gone, the item followed
    cs.hearted_chat = HEARTED
    cs.cycle()
    assert cs.copy_rows()


# ---- 6: a Post reposted for a notice is kept ------------------------------------------------
def test_a_post_reposted_for_a_notice_is_not_deleted_again_by_the_next_pass(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, title="Rennrad", price="50 €", match={"price": {"max": 100}})
    s.cycle()
    s.watch()
    s.set(price="500 €")
    s.cycle()  # deleted for not matching, reposted for the notice
    kept = {m.message_id for m in s.rows()}
    assert kept
    n = len(s.w.sent)
    s.cycle()
    s.set(price="600 €")
    s.cycle()
    assert not [r for r in s.since(n) if r.method == "deleteMessage"]
    assert {m.message_id for m in s.rows()} == kept
    assert s.rec().watched
    assert len(reply_notices(s.w, n)) == 1  # the next price change, told to the kept Post


# ---- 8: no notice while the copy is begun but not sent in full ------------------------------
def test_no_notice_goes_to_the_original_while_the_copy_is_still_being_sent(
    store: Store, clock: FakeClock
):
    cs = CopyScene(store, clock, title="Rennrad", price="120 €")
    cs.cycle()
    cs.hearted_chat = None
    cs.watch()
    cs.hearted_chat = HEARTED
    cs.w.tg_script = lambda r, k: (
        httpx.Response(400, json={"ok": False, "description": "boom"})
        if r.method.startswith("send") and r.chat_id == HEARTED else None)
    cs.set(price="90 €")
    n = len(cs.w.sent)
    try:
        cs.cycle()
    except Exception:  # noqa: BLE001  (the crash itself)
        pass
    assert reply_notices(cs.w, n) == []
    cs.w.tg_script = lambda r, k: None
    cs.cycle()
    (notice,) = reply_notices(cs.w, n)
    assert to(notice, HEARTED)
