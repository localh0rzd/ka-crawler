"""A 💩 on a Watch's Post dismisses the Thread for that Watch: the Post is deleted (by the
Source's turn) and the Watch never posts it again; another Watch's Post of it stays."""

from __future__ import annotations

import sqlite3

from tgpost import Poster
from tgpost.testing import FakeClock, FakeTelegram

from md_crawler.cycle import run_cycle
from md_crawler.posting import SOURCE, post_key
from md_crawler.store import Store, forget_mydealz_watch, rename_mydealz_watch
from md_crawler.testing import FakeMydealz, thread_json

from .test_hearted_by_item import (  # noqa: F401  (fixtures)
    heart, poster, post_both, recheck, store, two_watches, wall,
)
from .test_recheck import Wall, after


def poo(tg: FakeTelegram, store: Store, poster: Poster, watch: str) -> None:
    row = store.posts.messages(post_key(watch, "1"))[0]
    tg.heart(row.chat_id, row.message_id, emoji="💩", user=5)
    poster.poll_reactions()


def test_a_poo_deletes_one_watchs_post_and_the_thread_is_not_posted_again(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = two_watches()
    post_both(site, store, poster, cfg)
    ids = {m.message_id for m in store.posts.messages(post_key("a", "1"))}
    poo(tg, store, poster, "a")
    n = len(tg.sent)
    poster.end_dismissed(SOURCE)
    assert {int(r.json["message_id"]) for r in after(tg, n) if r.method == "deleteMessage"} == ids
    assert store.posts.messages(post_key("a", "1")) == []
    assert len(store.posts.messages(post_key("b", "1"))) > 0  # the other Watch's Post stays
    n = len(tg.sent)
    run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep)
    run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep)
    assert not [r for r in after(tg, n) if r.method.startswith("send")]
    assert store.dismissed("a", "1") and not store.dismissed("b", "1")


def test_a_dismissed_post_is_not_rechecked_or_edited_but_the_others_are(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = two_watches()
    post_both(site, store, poster, cfg)
    heart(tg, store, poster, "b")
    poo(tg, store, poster, "a")
    poster.end_dismissed(SOURCE)
    n = len(tg.sent)
    site.threads[0].update(title="Neuer Titel")
    recheck(site, store, poster, cfg, wall)
    edits = after(tg, n)
    assert edits and {r.chat_id for r in edits} == {cfg.watches[1].chat_id}


def test_a_poo_on_a_hearted_post_stops_following_the_thread(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = two_watches()
    post_both(site, store, poster, cfg)
    heart(tg, store, poster, "a")
    assert store.followed_threads()
    poo(tg, store, poster, "a")
    assert store.followed_threads() == []
    poster.end_dismissed(SOURCE)
    recheck(site, store, poster, cfg, wall)
    assert site.thread_requests == []


def test_removing_or_renaming_a_watch_carries_its_dismissals(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    post_both(site, store, poster, two_watches())
    poo(tg, store, poster, "a")
    db = sqlite3.connect(str(store._db.execute("PRAGMA database_list").fetchone()[2]))
    rename_mydealz_watch(db, "a", "renamed")
    db.commit()
    assert store.dismissed("renamed", "1") and not store.dismissed("a", "1")
    forget_mydealz_watch(db, "renamed")
    db.commit()
    db.close()
    assert not store.dismissed("renamed", "1")
