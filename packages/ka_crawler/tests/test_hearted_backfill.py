"""Setting or changing the Hearted chat copies what is already Hearted (paced, crash-safe, no
duplicates); copies in a former Hearted chat are never touched again; unsetting returns the
Change notices to replies to the originals."""

from __future__ import annotations

import httpx
import pytest

from ka_crawler.cycle import RuntimeState
from ka_crawler.posting import SOURCE, post_key
from ka_crawler.store import Store
from tgpost import copy_key
from tgpost.poster import TELEGRAM_MIN_GAP_S
from tgpost.testing import FakeClock

from .conftest import (
    CHAT, World, item, listing_html, listing_id, make_config, make_search, with_price,
)
from .test_cycle import cycle

HEARTED = -1003333333333
OTHER = -1005555555555
NAMES = ("private_vb", "commercial", "top")
ADS = tuple(listing_id(n) for n in NAMES)


def to(r, chat: int) -> bool:  # noqa: ANN001
    return str(r.chat_id) == str(chat)


def data(r) -> dict:  # noqa: ANN001
    return r.json if r.json is not None else r.fields


class Hearts:
    """Three listings posted into one chat; `chat` is the Hearted chat the cycles know."""

    def __init__(self, store: Store, clock: FakeClock) -> None:
        self.store, self.clock = store, clock
        self.w = World()
        self.w.set_search(*(item(n) for n in NAMES))
        self.price = "120 €"
        self.set()
        self.cfg = make_config(make_search(chat_id=CHAT))
        store.mark_seeded("rad")
        self.chat: int | None = None
        self.cycle()

    def set(self, price: str | None = None) -> None:
        self.price = price or self.price
        for n in NAMES:
            self.w.add_listing(n, with_price(listing_html(n), self.price))

    def cycle(self) -> None:
        chat = self.chat
        cycle(self.w, self.clock, self.store, self.cfg, state=RuntimeState(),
              hearted_chat=lambda: chat)

    def heart(self, *ads: str) -> None:
        for ad in ads:
            row = self.store.posts.messages(post_key("rad", ad))[0]
            self.w.heart(row.chat_id, row.message_id)

    def copies_in(self, chat: int) -> list[str]:
        return [ad for ad in ADS if self.store.posts.messages(copy_key(SOURCE, ad, chat))]

    def sends_to(self, chat: int, n: int = 0) -> list:
        return [r for r in self.w.sent[n:] if to(r, chat) and r.method.startswith("send")]

    def touched(self, chat: int, n: int) -> list:
        return [r for r in self.w.sent[n:] if to(r, chat)]


@pytest.fixture
def h(store: Store, clock: FakeClock) -> Hearts:
    return Hearts(store, clock)


def test_setting_the_chat_copies_every_hearted_item_paced(h: Hearts):
    h.heart(*ADS[:2])
    h.cycle()  # hearted, no Hearted chat yet: nothing is copied
    assert h.sends_to(HEARTED) == []
    n = len(h.w.sent)
    h.chat = HEARTED
    start = h.clock()
    h.cycle()
    assert h.copies_in(HEARTED) == list(ADS[:2])  # the item that is not Hearted has no copy
    sends = h.sends_to(HEARTED, n)
    assert len(sends) >= 4
    assert h.clock() - start >= (len(sends) - 1) * TELEGRAM_MIN_GAP_S  # through the send pacing
    for ad in ADS[:2]:
        rec = h.store.posts.copy(SOURCE, ad, HEARTED)
        assert rec is not None and rec.done
    m = len(h.w.sent)
    h.cycle()
    assert h.sends_to(HEARTED, m) == []  # done: nothing is sent twice


def test_a_restart_midway_through_the_backfill_makes_no_duplicates(h: Hearts):
    h.heart(*ADS)
    h.cycle()
    h.chat = HEARTED
    sent = {"n": 0}

    def fail_after_first_copy(r, n):  # noqa: ANN001, ANN202
        if r.method.startswith("send") and to(r, HEARTED):
            sent["n"] += 1
            if sent["n"] > 2:
                return httpx.Response(400, json={"ok": False, "description": "boom"})
        return None

    h.w.tg_script = fail_after_first_copy
    try:
        h.cycle()
    except Exception:  # noqa: BLE001  (the crash itself)
        pass
    done = [h.store.posts.copy(SOURCE, ad, HEARTED) for ad in ADS]
    assert any(rec is not None and not rec.done for rec in done)  # cut off midway
    h.w.tg_script = lambda r, n: None
    h.cycle()  # the restart
    h.cycle()
    for ad in ADS:
        rec = h.store.posts.copy(SOURCE, ad, HEARTED)
        assert rec is not None and rec.done
        rows = h.store.posts.messages(copy_key(SOURCE, ad, HEARTED))
        assert [m.role for m in rows].count("desc") == 1  # sent once, whatever was cut off
        assert len({m.message_id for m in rows}) == len(rows)


def test_changing_the_chat_copies_into_the_new_one_and_leaves_the_old_copies_alone(h: Hearts):
    h.chat = HEARTED
    h.heart(*ADS[:2])
    h.cycle()
    old_rows = {ad: h.store.posts.messages(copy_key(SOURCE, ad, HEARTED)) for ad in ADS[:2]}
    assert all(old_rows.values())
    n = len(h.w.sent)
    h.chat = OTHER
    h.cycle()
    assert h.copies_in(OTHER) == list(ADS[:2])
    assert h.touched(HEARTED, n) == []  # not edited, deleted or replied to
    m = len(h.w.sent)
    h.set(price="90 €")  # every item changes: edits and a Change notice, to the new copies only
    h.clock.advance(100_000)
    h.cycle()
    assert h.touched(HEARTED, m) == []
    assert [r for r in h.w.sent[m:] if to(r, OTHER) and r.method.startswith("edit")]
    assert [r for r in h.w.sent[m:] if to(r, OTHER) and "reply_parameters" in data(r)]
    for ad, rows in old_rows.items():
        assert h.store.posts.messages(copy_key(SOURCE, ad, HEARTED)) == rows


def test_a_stopped_copy_in_a_former_chat_is_not_deleted(h: Hearts):
    h.chat = HEARTED
    h.heart(ADS[0])
    h.cycle()
    h.chat = OTHER
    h.cycle()
    n = len(h.w.sent)
    row = h.store.posts.messages(post_key("rad", ADS[0]))[0]
    h.w.heart(row.chat_id, row.message_id, on=False)  # stops following: the copy in OTHER goes
    h.cycle()
    assert h.touched(HEARTED, n) == []
    assert [r for r in h.w.sent[n:] if to(r, OTHER) and r.method in ("deleteMessage", "deleteMessages")]
    assert h.store.posts.messages(copy_key(SOURCE, ADS[0], HEARTED))  # still in the old chat


def test_unsetting_the_chat_sends_later_notices_as_replies_to_the_originals(h: Hearts):
    h.chat = HEARTED
    h.heart(ADS[0])
    h.cycle()
    h.chat = None
    n = len(h.w.sent)
    h.set(price="90 €")
    h.clock.advance(100_000)
    h.cycle()
    assert h.touched(HEARTED, n) == []  # the copy is left alone
    replies = [data(r) for r in h.w.sent[n:] if r.method == "sendMessage" and to(r, CHAT)
               and "reply_parameters" in data(r)]
    assert replies and replies[0]["reply_parameters"]["message_id"] in {
        m.message_id for m in h.store.posts.messages(post_key("rad", ADS[0]))}

