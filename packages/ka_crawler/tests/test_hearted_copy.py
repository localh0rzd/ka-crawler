"""The Hearted copy: hearting a Post sends one full copy to the Hearted chat, marks the
original, and from then on only the copy is edited and told about changes."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from ka_crawler.cycle import RuntimeState
from ka_crawler.posting import SOURCE
from ka_crawler.store import Store
from tgpost import COPY_MARKER, copy_key
from tgpost.testing import FakeClock

from .test_cycle import cycle, json_of  # noqa: F401
from .test_hearted_by_item import AD, Pair
from .test_update import Scene

HEARTED = -1003333333333
HEARTED_GROUP = -1004444444444
TITLE = "Rennrad Triban"


def to(r, chat: int) -> bool:  # noqa: ANN001
    return str(r.chat_id) == str(chat)


def data(r) -> dict:  # noqa: ANN001
    return r.json if r.json is not None else r.fields


class CopyScene(Scene):
    """A Scene whose cycles know a Hearted chat."""

    hearted_chat: int | None = HEARTED

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        if self.runner is not None:
            self.w.add_channel(HEARTED, HEARTED_GROUP)
            self.runner.poster.discover([HEARTED])

    def cycle(self) -> None:
        chat = self.hearted_chat
        if self.runner is not None:
            self.runner.cycle(hearted_chat=lambda: chat)
        else:
            cycle(self.w, self.clock, self.store, self.cfg, state=RuntimeState(),
                  hearted_chat=lambda: chat)

    def copy_rows(self) -> list:
        return self.store.posts.messages(copy_key(SOURCE, self.ad, HEARTED))

    def copy_sends(self, n: int = 0) -> list:
        return [r for r in self.since(n) if to(r, HEARTED)
                and r.method in ("sendMessage", "sendPhoto", "sendMediaGroup")]


@pytest.fixture
def cs(store: Store, clock: FakeClock) -> CopyScene:
    s = CopyScene(store, clock, title=TITLE, price="120 €")
    s.cycle()
    return s


def test_hearting_sends_one_full_copy_and_marks_the_original(cs: CopyScene):
    original = cs.first()
    n = len(cs.w.sent)
    cs.watch()
    assert cs.copy_rows()  # the copy is in the Message map
    sends = cs.copy_sends(n)
    assert [r.method for r in sends] == ["sendMediaGroup", "sendMessage"]  # one copy
    group = sends[0].media
    assert len(group) == 3
    assert "Rennrad Triban" in group[0]["caption"]
    assert data(sends[1])["text"] == "Erste Beschreibung"
    assert "🔎" in group[0]["caption"]  # the Watches line
    marked = [r for r in cs.since(n) if r.method == "editMessageCaption"
              and data(r)["message_id"] == original.message_id]
    assert len(marked) == 1
    caption = data(marked[0])["caption"]
    copy_first = cs.copy_rows()[0]
    assert caption.startswith(f"{COPY_MARKER} https://t.me/c/{str(HEARTED)[4:]}/{copy_first.message_id}")


def test_the_original_is_not_edited_after_the_copy_exists(cs: CopyScene):
    cs.watch()
    original = cs.first()
    n = len(cs.w.sent)
    cs.set(desc="Neue Beschreibung", price="90 €", photos=[0, 1])
    cs.cycle()
    touched = [r for r in cs.since(n) if data(r).get("message_id") == original.message_id
               and to(r, original.chat_id)]
    assert touched == []
    copy_edits = [r for r in cs.since(n) if r.method.startswith("edit")
                  and to(r, HEARTED)]
    assert copy_edits  # the copy follows the item


def test_a_price_change_is_told_as_a_reply_to_the_copy(cs: CopyScene):
    cs.watch()
    copy_first = cs.copy_rows()[0]
    original = cs.first()
    n = len(cs.w.sent)
    cs.set(price="90 €")
    cs.cycle()
    replies = [data(r) for r in cs.since(n)
               if r.method == "sendMessage" and "reply_parameters" in data(r)]
    assert len(replies) == 1
    assert str(replies[0]["chat_id"]) == str(HEARTED)
    assert replies[0]["reply_parameters"]["message_id"] == copy_first.message_id
    assert True


def test_a_second_watchs_heart_makes_no_second_copy_and_the_copy_names_both_watches(
    store: Store, clock: FakeClock
):
    p = Pair(store, clock)
    chat = lambda: HEARTED  # noqa: E731

    def run() -> None:
        cycle(p.w, clock, store, p.cfg, state=RuntimeState(), hearted_chat=chat)

    p.heart("rad")
    run()
    n = len(p.w.sent)
    rec = store.posts.copy(SOURCE, AD, HEARTED)
    assert rec is not None and rec.done and rec.watches == ("rad",)
    copy_rows = store.posts.messages(copy_key(SOURCE, AD, HEARTED))
    assert copy_rows
    sends = [r for r in p.w.sent if to(r, HEARTED) and r.method.startswith("send")]
    p.heart("bike")
    run()
    assert [r for r in p.w.sent if to(r, HEARTED) and r.method.startswith("send")] == sends
    rec = store.posts.copy(SOURCE, AD, HEARTED)
    assert rec is not None and sorted(rec.watches) == ["bike", "rad"]
    edits = [data(r) for r in p.w.sent[n:] if r.method.startswith("edit") and to(r, HEARTED)]
    assert any("rad" in (e.get("caption") or e.get("text") or "")
               and "bike" in (e.get("caption") or e.get("text") or "") for e in edits)
    # both originals carry the marker
    for search in ("rad", "bike"):
        assert any(r.method == "editMessageCaption" and COPY_MARKER in data(r).get("caption", "")
                   and to(r, p.first(search).chat_id) for r in p.w.sent)


def test_an_item_that_stops_matching_keeps_its_copy(cs: CopyScene):
    cs.watch()
    n = len(cs.w.sent)
    cs.w.set_search()  # the search no longer lists the item
    cs.set(desc="Geändert")
    cs.cycle()
    assert cs.copy_rows()
    assert any(r.method.startswith("edit") and to(r, HEARTED)
               for r in cs.since(n))
    deletes = [r for r in cs.since(n) if r.method == "deleteMessage"
               and to(r, HEARTED)]
    assert deletes == []


def test_a_gone_ad_marks_the_copy_and_tells_it_there(cs: CopyScene):
    cs.watch()
    copy_first = cs.copy_rows()[0]
    n = len(cs.w.sent)
    cs.w.listing_status[cs.ad] = 410
    cs.cycle()
    notices = [data(r) for r in cs.since(n) if r.method == "sendMessage"
               and "reply_parameters" in data(r) and to(r, HEARTED)]
    assert notices and notices[0]["reply_parameters"]["message_id"] == copy_first.message_id


def test_without_a_hearted_chat_nothing_is_copied(store: Store, clock: FakeClock):
    s = CopyScene(store, clock, title=TITLE)
    s.hearted_chat = None
    s.cycle()
    n = len(s.w.sent)
    s.watch()
    assert s.copy_sends(n) == []
    assert s.store.posts.copy(SOURCE, s.ad, HEARTED) is None
    s.set(desc="Neu")
    s.cycle()
    assert any(r.method.startswith("edit") for r in s.since(n))  # the original is edited as before


def test_comments_mode_copy_has_the_description_as_comment(store: Store, clock: FakeClock):
    s = CopyScene(store, clock, comments=True, desc="Sehr schöne Beschreibung")
    s.cycle()
    s.watch()
    sends = s.copy_sends()
    assert sends  # the channel post
    group_msgs = [data(r) for r in s.w.sent if str(r.chat_id) == str(HEARTED_GROUP)]
    assert any("Sehr schöne Beschreibung" in (m.get("text") or "") for m in group_msgs)


def test_a_crash_mid_copy_leads_to_neither_duplicate_nor_loss(store: Store, clock: FakeClock):
    s = CopyScene(store, clock, title=TITLE, desc="Beschreibung")
    s.cycle()
    s.heart()

    def fail_text(r, n):  # noqa: ANN001, ANN202
        if r.method == "sendMessage" and r.json and r.json.get("chat_id") == HEARTED:
            return httpx.Response(400, json={"ok": False, "description": "boom"})
        return None

    s.w.tg_script = fail_text
    try:
        s.cycle()
    except Exception:  # noqa: BLE001  (the crash itself)
        pass
    record = store.posts.copy(SOURCE, s.ad, HEARTED)
    assert record is not None and not record.done
    albums = [r for r in s.w.sent if to(r, HEARTED) and r.method == "sendMediaGroup"]
    assert len(albums) == 1
    s.w.tg_script = lambda r, n: None
    s.cycle()  # the restart
    record = store.posts.copy(SOURCE, s.ad, HEARTED)
    assert record is not None and record.done
    assert len([r for r in s.w.sent if to(r, HEARTED) and r.method == "sendMediaGroup"]) == 1
    roles = [m.role for m in s.copy_rows()]
    assert roles.count("album") == 3 and "desc" in roles
    s.cycle()
    assert len([r for r in s.w.sent if to(r, HEARTED) and r.method.startswith("send")]) == 2


# ---- stopping and the end of a copy --------------------------------------------------------
def copy_deletes(s: CopyScene, n: int = 0) -> list[int]:
    return sorted(data(r)["message_id"] for r in s.since(n)
                  if r.method == "deleteMessage" and to(r, HEARTED))


def test_a_broken_heart_on_any_message_of_the_copy_stops_following_and_deletes_it(cs: CopyScene):
    cs.watch()
    rows = cs.copy_rows()
    n = len(cs.w.sent)
    cs.w.heart(rows[1].chat_id, rows[1].message_id, emoji="💔")
    cs.cycle()
    assert copy_deletes(cs, n) == sorted(r.message_id for r in rows)
    assert cs.copy_rows() == [] and cs.store.posts.copy(SOURCE, cs.ad, HEARTED) is None
    assert not cs.store.is_watched(cs.ad)
    m = len(cs.w.sent)
    cs.set(price="50 €")
    cs.clock.advance(100_000)
    cs.cycle()
    assert not [r for r in cs.since(m) if to(r, HEARTED)]  # nothing more happens to it
    assert cs.copy_rows() == []


def test_a_broken_heart_count_on_a_channel_copy_stops_following(cs: CopyScene):
    cs.watch()
    rows = cs.copy_rows()
    n = len(cs.w.sent)
    cs.w.heart_count(rows[0].chat_id, rows[0].message_id, 1, emoji="💔")
    cs.cycle()
    assert copy_deletes(cs, n) == sorted(r.message_id for r in rows)
    assert not cs.store.is_watched(cs.ad)


def test_taking_the_heart_off_the_original_stops_following_and_deletes_the_copy(cs: CopyScene):
    cs.watch()
    rows = cs.copy_rows()
    n = len(cs.w.sent)
    cs.heart(on=False)
    cs.cycle()
    assert copy_deletes(cs, n) == sorted(r.message_id for r in rows)
    assert cs.copy_rows() == [] and not cs.store.is_watched(cs.ad)


def test_a_heart_on_the_copy_itself_is_no_heart_on_a_post(store: Store, clock: FakeClock):
    s = CopyScene(store, clock, title=TITLE)
    s.cycle()
    s.watch()
    row = s.copy_rows()[0]
    s.heart(s.first(), on=False)  # the original is not hearted any more ...
    s.w.heart(row.chat_id, row.message_id)  # ... a ❤ on the copy does not bring it back
    s.cycle()
    assert not s.store.is_watched(s.ad) and s.copy_rows() == []


def test_a_copy_that_cannot_be_deleted_is_marked_and_no_longer_touched(cs: CopyScene):
    cs.watch()
    rows = cs.copy_rows()
    cs.w.tg_script = lambda r, n: (
        httpx.Response(400, json={"ok": False, "description": "Bad Request: message can't be deleted"})
        if r.method == "deleteMessage" and to(r, HEARTED) else None)
    n = len(cs.w.sent)
    cs.heart(on=False)
    cs.cycle()
    shown = [data(r) for r in cs.since(n) if r.method.startswith("edit") and to(r, HEARTED)]
    assert len(shown) == len(rows)
    assert all("✖ Nicht mehr verfolgt" in (e.get("caption") or e.get("text") or "") for e in shown)
    assert cs.copy_rows() == [] and cs.store.posts.copy(SOURCE, cs.ad, HEARTED) is None
    m = len(cs.w.sent)
    cs.set(price="50 €")
    cs.clock.advance(100_000)
    cs.cycle()
    assert [r for r in cs.since(m) if to(r, HEARTED)] == []


def test_a_gone_ads_copy_stays_marked_with_a_notice_and_following_ends(cs: CopyScene):
    cs.watch()
    rows = cs.copy_rows()
    n = len(cs.w.sent)
    cs.w.listing_status[cs.ad] = 410
    cs.cycle()
    assert copy_deletes(cs, n) == []
    head = [data(r) for r in cs.since(n) if r.method == "editMessageCaption"
            and data(r)["message_id"] == rows[0].message_id]
    assert head and head[-1]["caption"].startswith("❌")
    assert not cs.store.is_watched(cs.ad)
    assert cs.store.posts.copy(SOURCE, cs.ad, HEARTED) is None  # nothing left to resume


def test_hearting_again_after_a_stop_makes_a_new_copy(cs: CopyScene):
    cs.watch()
    old = {r.message_id for r in cs.copy_rows()}
    cs.heart(on=False)
    cs.cycle()
    assert cs.copy_rows() == []
    n = len(cs.w.sent)
    cs.heart()
    cs.cycle()
    new = {r.message_id for r in cs.copy_rows()}
    assert new and not new & old
    assert [r.method for r in cs.copy_sends(n)] == ["sendMediaGroup", "sendMessage"]
    rec = cs.store.posts.copy(SOURCE, cs.ad, HEARTED)
    assert rec is not None and rec.done and not rec.stopped


def test_an_original_whose_copy_was_deleted_by_hand_gets_a_new_copy(cs: CopyScene):
    cs.watch()
    old = {r.message_id for r in cs.copy_rows()}
    cs.w.tg_script = lambda r, n: (
        httpx.Response(400, json={"ok": False, "description": "Bad Request: message to edit not found"})
        if r.method.startswith("edit") and to(r, HEARTED) else None)
    cs.set(title="Rennrad Triban 500", price="90 €")
    cs.cycle()  # the edit finds the copy gone
    cs.w.tg_script = lambda r, n: None
    assert not {r.message_id for r in cs.copy_rows()} & old
    cs.heart()  # hearting the original again
    cs.cycle()
    new = {r.message_id for r in cs.copy_rows()}
    assert new and not new & old


def test_a_notice_on_a_copy_deleted_by_hand_forgets_it(cs: CopyScene):
    cs.watch()

    def gone(r, n):  # noqa: ANN001, ANN202
        if r.method == "sendMessage" and to(r, HEARTED) and "reply_parameters" in (r.json or {}):
            return httpx.Response(400, json={
                "ok": False, "description": "Bad Request: message to be replied not found"})
        return None

    cs.w.tg_script = gone
    cs.set(price="90 €")
    cs.cycle()
    assert cs.store.posts.copy(SOURCE, cs.ad, HEARTED) is None
    cs.w.tg_script = lambda r, n: None
    cs.cycle()  # still hearted: the copy is made again
    assert cs.copy_rows()
