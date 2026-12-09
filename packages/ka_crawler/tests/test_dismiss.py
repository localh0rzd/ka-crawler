"""A 💩 on a search's Post dismisses the listing for that search: the Post goes at the next
cycle and the search never posts it again; another search's Post of it stays."""

from __future__ import annotations

import sqlite3

import pytest

from ka_crawler.posting import post_key
from ka_crawler.store import Store, followed_count, forget_search, rename_search

from tgpost.testing import deleted_messages

from .conftest import FakeClock
from .test_hearted_by_item import AD, Pair


@pytest.fixture
def pair(store: Store, clock: FakeClock) -> Pair:
    return Pair(store, clock)


def poo(pair: Pair, search: str) -> None:
    row = pair.first(search)
    pair.w.heart(row.chat_id, row.message_id, emoji="💩", user=5)


def test_a_poo_deletes_the_post_and_the_listing_is_not_posted_again(pair: Pair):
    ids = {m.message_id for m in pair.store.posts.messages(post_key("rad", AD))}
    n = len(pair.w.sent)
    poo(pair, "rad")
    pair.cycle()
    gone = {m for _, m in deleted_messages(pair.w.sent[n:])}
    assert gone == ids and pair.store.posts.messages(post_key("rad", AD)) == []
    assert pair.store.posts.is_dismissed(post_key("rad", AD))
    n = len(pair.w.sent)
    pair.set(title="Neuer Titel")  # it changes on the site: still not posted, not edited
    pair.cycle()
    pair.cycle()
    assert not [r for r in pair.w.sent[n:] if r.method.startswith("send")]
    assert not pair.edits_of("rad")


def test_another_searchs_post_of_the_same_listing_stays_and_is_still_edited(pair: Pair):
    pair.heart("bike")
    poo(pair, "rad")
    pair.cycle()
    assert pair.store.posts.messages(post_key("rad", AD)) == []
    assert len(pair.store.posts.messages(post_key("bike", AD))) > 0
    assert pair.store.is_watched(AD)
    assert [r.search_name for r in pair.store.followers(AD)] == ["bike"]
    pair.set(title="Neuer Titel")
    pair.cycle()
    assert pair.edits_of("bike") and not pair.edits_of("rad")


def test_a_poo_on_a_hearted_post_stops_following_it(pair: Pair):
    pair.heart("rad")
    pair.cycle()
    assert pair.store.is_watched(AD)
    poo(pair, "rad")
    pair.cycle()
    assert not pair.store.is_watched(AD) and pair.store.followers(AD) == []
    before = pair.fetches()
    pair.cycle()
    assert pair.fetches() == before  # nothing follows it any more


def test_a_new_search_of_the_same_name_starts_afresh_and_a_rename_keeps_the_dismissal(
    pair: Pair, db_path
):
    poo(pair, "rad")
    pair.cycle()
    db = sqlite3.connect(str(db_path))
    rename_search(db, "rad", "renamed")
    db.commit()
    assert pair.store.posts.is_dismissed(post_key("renamed", AD))
    assert not pair.store.posts.is_dismissed(post_key("rad", AD))
    forget_search(db, "renamed")
    db.commit()
    assert not pair.store.posts.is_dismissed(post_key("renamed", AD))
    db.close()


def test_followed_count_tolerates_a_state_file_from_before_dismissals(db_path):
    db = sqlite3.connect(str(db_path))
    Store(str(db_path)).close()
    db.execute("DROP TABLE dismissed")
    assert followed_count(db) == 0
    db.close()
