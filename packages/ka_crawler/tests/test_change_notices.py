"""Change notices on Hearted listings: a price or reserved change and gone are told in a new
message that replies to the Post; every other change is only edited in."""

from __future__ import annotations

from pathlib import Path

import httpx

from ka_crawler.store import Store
from tgpost import AVAILABLE_AGAIN, GONE, RESERVED
from tgpost.testing import FakeClock

from .test_cycle import json_of
from .test_update import Scene

TITLE = "Rennrad Triban"


def notices(scene: Scene, n: int) -> list[dict]:
    """The text messages sent since `n` that reply to a message (Change notices)."""
    return [json_of(r) for r in scene.since(n)
            if r.method == "sendMessage" and "reply_parameters" in json_of(r)]


def hearted(store: Store, clock: FakeClock, **kw: object) -> Scene:
    scene = Scene(store, clock, title=TITLE, price="120 €", **kw)  # type: ignore[arg-type]
    scene.cycle()
    scene.watch()
    return scene


def test_a_price_drop_sends_one_reply_to_the_post_naming_old_and_new_price(
    store: Store, clock: FakeClock
):
    s = hearted(store, clock)
    first = s.first()
    n = len(s.w.sent)
    s.set(price="90 €")
    s.cycle()
    (notice,) = notices(s, n)
    assert notice["text"] == f"{TITLE}\n💶 120 € → 90 €"
    assert notice["chat_id"] == first.chat_id
    assert notice["reply_parameters"] == {"message_id": first.message_id}
    assert [r.method for r in s.since(n)].count("editMessageCaption") == 1  # edited as before
    s.cycle()
    assert len(notices(s, n)) == 1  # told once


def test_a_price_rise_is_told_too(store: Store, clock: FakeClock):
    s = hearted(store, clock)
    n = len(s.w.sent)
    s.set(price="150 €")
    s.cycle()
    assert notices(s, n)[0]["text"].endswith("💶 120 € → 150 €")


def test_price_and_reserved_in_one_recheck_give_one_notice_listing_both(
    store: Store, clock: FakeClock
):
    s = hearted(store, clock)
    n = len(s.w.sent)
    s.set(price="90 €", reserved=True)
    s.cycle()
    (notice,) = notices(s, n)
    assert notice["text"] == f"{TITLE}\n💶 120 € → 90 €\n{RESERVED}"


def test_reserved_and_available_again_each_send_a_notice(store: Store, clock: FakeClock):
    s = hearted(store, clock)
    n = len(s.w.sent)
    s.set(reserved=True)
    s.cycle()
    assert [x["text"] for x in notices(s, n)] == [f"{TITLE}\n{RESERVED}"]
    s.set(reserved=False)
    s.cycle()
    assert [x["text"] for x in notices(s, n)][1:] == [f"{TITLE}\n{AVAILABLE_AGAIN}"]


def test_description_only_and_photo_only_changes_send_no_notice(store: Store, clock: FakeClock):
    s = hearted(store, clock)
    n = len(s.w.sent)
    s.set(desc="Ganz andere Beschreibung")
    s.cycle()
    s.set(photos=[0, 1], title="Anderer Titel")
    s.cycle()
    assert len(s.since(n)) > 0 and notices(s, n) == []  # edited, not told


def test_a_listing_that_is_not_hearted_sends_no_notice(store: Store, clock: FakeClock):
    s = Scene(store, clock, title=TITLE, price="120 €")
    s.cycle()
    n = len(s.w.sent)
    s.set(price="90 €")
    s.cycle()
    assert s.since(n) == []


def test_gone_sends_a_notice_ends_following_and_marks_the_post(store: Store, clock: FakeClock):
    s = hearted(store, clock)
    first = s.first()
    n = len(s.w.sent)
    s.w.listing_status[s.ad] = 410
    s.cycle()
    (notice,) = notices(s, n)
    assert notice["text"] == f"{TITLE}\n{GONE}"
    assert notice["reply_parameters"] == {"message_id": first.message_id}
    assert [r.method for r in s.since(n)] == ["sendMessage", "editMessageCaption"]
    assert not store.is_watched(s.ad)


def test_a_notice_that_could_not_be_sent_is_sent_at_the_next_recheck(
    store: Store, clock: FakeClock
):
    s = hearted(store, clock)
    n = len(s.w.sent)
    s.set(price="90 €")
    s.w.tg_script = lambda r, k: httpx.Response(500) if r.method == "sendMessage" else None
    clock.sleep = lambda secs: None  # type: ignore[method-assign]
    s.cycle()
    assert notices(s, n) == []
    s.w.tg_script = lambda r, k: None
    s.cycle()
    assert [x["text"] for x in notices(s, n)] == [f"{TITLE}\n💶 120 € → 90 €"]


def test_a_post_deleted_for_not_matching_is_posted_again_before_its_notice(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, title=TITLE, price="50 €", match={"price": {"max": 100}})
    s.cycle()
    s.watch()
    n = len(s.w.sent)
    s.set(price="500 €")  # no longer matches: the Post is deleted, the price change is told
    s.cycle()
    methods = [r.method for r in s.since(n)]
    assert methods[0] == "deleteMessages"
    posted = [i for i, m in enumerate(methods) if m == "sendMediaGroup"]
    told = [i for i, r in enumerate(s.since(n))
            if r.method == "sendMessage" and "reply_parameters" in json_of(r)]
    assert posted and told and max(posted) < told[0]
    (notice,) = notices(s, n)
    assert notice["text"] == f"{TITLE}\n💶 50 € → 500 €"
    assert s.rows("album")  # the reposted Post is in the Message map, the notice replies to it
    assert notice["reply_parameters"]["message_id"] == s.rows("album")[0].message_id


class TestRestart:
    def test_the_first_recheck_after_a_restart_sends_no_notice_for_what_was_told(
        self, store: Store, clock: FakeClock, db_path: Path
    ):
        s = hearted(store, clock)
        s.set(price="90 €")
        s.cycle()  # told
        n = len(s.w.sent)
        store.close()
        s.store = Store(db_path)  # a restarted process: new store, new runtime state
        s.cycle()
        assert notices(s, n) == []
        s.store.close()

    def test_a_change_while_the_service_was_off_is_told(
        self, store: Store, clock: FakeClock, db_path: Path
    ):
        s = hearted(store, clock)
        n = len(s.w.sent)
        store.close()
        s.set(price="90 €")  # changed while off
        s.store = Store(db_path)
        s.cycle()
        assert [x["text"] for x in notices(s, n)] == [f"{TITLE}\n💶 120 € → 90 €"]
        s.store.close()

    def test_a_listing_without_a_known_baseline_only_records_it(
        self, store: Store, clock: FakeClock, db_path: Path
    ):
        s = hearted(store, clock)
        store._db.execute("UPDATE listings SET title = NULL, price_text = NULL, reserved = NULL")
        store._db.commit()  # a state file from before Change notices
        n = len(s.w.sent)
        s.set(price="90 €")
        s.cycle()
        assert notices(s, n) == []
        s.set(price="80 €")
        s.cycle()
        assert [x["text"] for x in notices(s, n)] == [f"{TITLE}\n💶 90 € → 80 €"]
