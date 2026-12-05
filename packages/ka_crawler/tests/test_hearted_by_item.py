"""Hearted belongs to the item, not to one Post: an item two searches posted is followed once."""

from __future__ import annotations

import sqlite3

import pytest

from ka_crawler.cycle import RuntimeState
from ka_crawler.posting import GONE_PREFIX, SOURCE, post_key
from ka_crawler.store import Store, forget_search, rename_search
from tgpost import SentMessage

from .conftest import (
    CHAT, FakeClock, World, item, listing_html, listing_id, make_config, make_search,
    with_description, with_title,
)
from .test_cycle import cycle, json_of

NAME = "private_vb"
AD = listing_id(NAME)
CHAT_B = CHAT + 1


class Pair:
    """One listing that two searches, "rad" and "bike", both posted (each into its own chat)."""

    def __init__(self, store: Store, clock: FakeClock) -> None:
        self.store, self.clock = store, clock
        self.w = World()
        self.w.set_search(item(NAME))
        self.title = None
        self.set()
        self.cfg = make_config(
            make_search(name="rad", chat_id=CHAT), make_search(name="bike", chat_id=CHAT_B)
        )
        store.mark_seeded("rad")
        store.mark_seeded("bike")
        self.cycle()

    def set(self, **kw: str) -> None:
        page = with_description(listing_html(NAME), kw.get("desc", "Erste Beschreibung"))
        if "title" in kw:
            page = with_title(page, kw["title"])
        self.w.add_listing(NAME, page)

    def cycle(self) -> None:
        cycle(self.w, self.clock, self.store, self.cfg, state=RuntimeState())

    def first(self, search: str) -> SentMessage:
        return self.store.posts.messages(post_key(search, AD))[0]

    def heart(self, search: str, *, on: bool = True) -> None:
        row = self.first(search)
        self.w.heart(row.chat_id, row.message_id, on=on)

    def fetches(self) -> int:
        return len(self.w.listing_requests())

    def edits_of(self, search: str) -> list:
        chat = CHAT if search == "rad" else CHAT_B
        return [r for r in self.w.sent if r.method.startswith("edit") and r.chat_id == chat]


@pytest.fixture
def pair(store: Store, clock: FakeClock) -> Pair:
    return Pair(store, clock)


def test_both_searches_posted_the_listing(pair: Pair):
    assert pair.store.posts.posts_of_item(SOURCE, AD) == [post_key("bike", AD), post_key("rad", AD)]
    assert not pair.store.is_watched(AD)


def test_a_listing_hearted_in_two_searches_is_fetched_once_and_both_posts_are_updated(pair: Pair):
    pair.heart("rad")
    pair.heart("bike")
    pair.cycle()
    assert pair.store.is_watched(AD)
    assert [r.search_name for r in pair.store.followers(AD)] == ["bike", "rad"]
    pair.set(title="Neuer Titel")
    before = pair.fetches()
    pair.cycle()
    assert pair.fetches() == before + 1  # one fetch, not one per search
    for search in ("rad", "bike"):
        [edit] = pair.edits_of(search)[:1]
        assert "Neuer Titel" in json_of(edit)["caption"]


def test_hearting_one_post_brings_every_post_of_the_item_up_to_date(pair: Pair):
    pair.heart("rad")
    pair.cycle()
    pair.set(title="Neuer Titel")
    pair.cycle()
    assert pair.edits_of("rad") and pair.edits_of("bike")


def test_unhearting_one_post_keeps_the_item_hearted_and_the_last_one_stops_it(pair: Pair):
    pair.heart("rad")
    pair.heart("bike")
    pair.cycle()
    pair.heart("rad", on=False)
    pair.cycle()
    assert pair.store.is_watched(AD)
    assert [r.search_name for r in pair.store.followers(AD)] == ["bike", "rad"]
    before = pair.fetches()
    pair.cycle()
    assert pair.fetches() == before + 1  # still followed
    pair.heart("bike", on=False)
    pair.cycle()
    assert not pair.store.is_watched(AD) and pair.store.followers(AD) == []
    before = pair.fetches()
    pair.cycle()
    assert pair.fetches() == before  # not fetched any more


def test_a_gone_listing_marks_both_posts_and_stops_following(pair: Pair):
    pair.heart("rad")
    pair.cycle()
    pair.w.listing_status[AD] = 404
    n = len(pair.w.sent)
    pair.cycle()
    gone = [r for r in pair.w.sent[n:] if GONE_PREFIX in json_of(r).get("caption", "")]
    assert {r.chat_id for r in gone} == {CHAT, CHAT_B}
    assert not pair.store.is_watched(AD)
    assert pair.store.posts.messages(post_key("rad", AD)) == []
    assert pair.store.posts.messages(post_key("bike", AD)) == []


def test_a_search_that_only_rejected_the_listing_is_not_a_follower(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item(NAME))
    w.add_listing(NAME, listing_html(NAME))
    cfg = make_config(
        make_search(name="rad", chat_id=CHAT),
        make_search(name="strict", chat_id=CHAT_B, match={"all": ["gibtesnicht"]}),
    )
    store.mark_seeded("rad")
    store.mark_seeded("strict")
    cycle(w, clock, store, cfg, state=RuntimeState())
    row = store.posts.messages(post_key("rad", AD))[0]
    w.heart(row.chat_id, row.message_id)
    cycle(w, clock, store, cfg, state=RuntimeState())
    assert [r.search_name for r in store.followers(AD)] == ["rad"]
    assert store.posts.posts_of_item(SOURCE, AD) == [post_key("rad", AD)]
    assert [r.ad_id for r in store.watched("strict")] == []


def test_the_start_of_run_resync_agrees_with_the_message_map_by_item(store: Store):
    for search in ("rad", "bike"):
        store.save(search, "1", teaser_hash="x", desc_hash="y", matched=True, notified=True)
        store.posts.add_messages(post_key(search, "1"), [SentMessage(1, 10 if search == "rad" else 20, "album", 0, "u", "t")])
    store.posts.set_hearted(1, 20, True)  # only the "bike" Post carries a heart
    store.resync_watched()
    assert store.is_watched("1")  # the item is Hearted, for both searches
    assert [r.ad_id for r in store.watched("rad")] == ["1"]
    store.posts.set_hearted(1, 20, False)
    store.resync_watched()
    assert not store.is_watched("1") and store.watched("rad") == []


def test_the_resync_keeps_an_item_whose_posts_are_gone_from_the_map(store: Store):
    store.save("rad", "1", teaser_hash="x", desc_hash="y", matched=True, notified=True)
    store.set_watched("1", True)
    store.resync_watched()
    assert store.is_watched("1")


def test_forgetting_a_search_keeps_the_hearted_item_another_search_posted(pair: Pair):
    pair.heart("bike")
    pair.cycle()
    forget_search(pair.store._db, "rad")
    pair.store._db.commit()
    assert pair.store.is_watched(AD)
    assert [r.search_name for r in pair.store.followers(AD)] == ["bike"]
    forget_search(pair.store._db, "bike")
    pair.store._db.commit()
    assert not pair.store.is_watched(AD)  # no search posted it any more


def test_renaming_a_search_keeps_its_hearted_items(pair: Pair):
    pair.heart("rad")
    pair.cycle()
    rename_search(pair.store._db, "rad", "renner")
    pair.store._db.commit()
    assert pair.store.is_watched(AD)
    assert [r.search_name for r in pair.store.followers(AD)] == ["bike", "renner"]
    assert pair.store.posts.posts_of_item(SOURCE, AD) == [post_key("bike", AD), post_key("renner", AD)]


def test_the_hearted_table_has_one_row_per_item(pair: Pair):
    pair.heart("rad")
    pair.heart("bike")
    pair.cycle()
    rows = pair.store._db.execute("SELECT ad_id FROM ka_hearted").fetchall()
    assert rows == [(AD,)]
