"""Hearted belongs to the Thread, not to one Watch's Post: a Thread two Watches posted is
re-checked once, and followed until no Post of it carries a heart."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from tgpost import Poster, removed_watch
from tgpost.testing import TOKEN, FakeClock, FakeTelegram
from watchconfig import MatchRule

from md_crawler.config import Config, Watch
from md_crawler.cycle import run_cycle, run_recheck
from md_crawler.posting import SOURCE, post_key
from md_crawler.store import Store, forget_mydealz_watch, rename_mydealz_watch
from md_crawler.testing import CHAT, FakeMydealz, thread_json

from .test_recheck import (
    AVAILABLE_AGAIN, EXPIRED, GONE, HOUR, Wall, after, body, caption,
)

CHAT_B = CHAT + 1


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "state.db")


@pytest.fixture
def wall() -> Wall:
    return Wall()


@pytest.fixture
def poster(tg: FakeTelegram, db: sqlite3.Connection, store: Store) -> Poster:
    """A Poster whose hearts reach the Store as the Source wires it."""
    clock = FakeClock()
    tg.clock = clock
    return Poster(tg.client, TOKEN, clock.sleep, clock, store.posts, download=tg.download,
                  on_hearted=store.on_hearted)


def two_watches() -> Config:
    return Config(
        (Watch("a", CHAT, MatchRule(), True), Watch("b", CHAT_B, MatchRule(), True)),
        recheck_interval=HOUR, admin_chat_id=99,
    )


def post_both(site: FakeMydealz, store: Store, poster: Poster, cfg: Config) -> None:
    site.threads = [thread_json(1)]
    run_cycle(cfg, store, site.client, poster=poster, sleep=FakeClock().sleep)
    site.requests.clear()


def heart(tg: FakeTelegram, store: Store, poster: Poster, watch: str, *, on: bool = True) -> None:
    row = store.posts.messages(post_key(watch, "1"))[0]
    tg.heart(row.chat_id, row.message_id, on=on)
    poster.poll_reactions()


def recheck(site: FakeMydealz, store: Store, poster: Poster, cfg: Config, wall: Wall, **kw):
    return run_recheck(cfg, store, site.client, poster=poster, now=wall,
                       sleep=FakeClock().sleep, **kw)


def test_a_thread_posted_by_two_watches_is_fetched_once_and_both_posts_are_edited(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = two_watches()
    post_both(site, store, poster, cfg)
    assert store.posts.posts_of_item(SOURCE, "1") == [post_key("a", "1"), post_key("b", "1")]
    heart(tg, store, poster, "a")
    n = len(tg.sent)
    site.threads[0].update(title="Neuer Titel")
    report = recheck(site, store, poster, cfg, wall)
    assert report.checked == 1 and len(site.thread_requests) == 1  # once, not once per Watch
    edits = after(tg, n)
    assert sorted(r.chat_id for r in edits) == [CHAT, CHAT_B]
    assert all(r.method == "editMessageCaption" and caption(r).startswith("Neuer Titel") for r in edits)
    assert store._db.execute("SELECT COUNT(*) FROM md_hearted").fetchone()[0] == 1


def test_unhearting_one_post_keeps_the_thread_followed_and_the_last_one_stops_it(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = two_watches()
    post_both(site, store, poster, cfg)
    heart(tg, store, poster, "a")
    heart(tg, store, poster, "b")
    heart(tg, store, poster, "a", on=False)
    assert store.due_rechecks(wall(), HOUR, 10) == [("1", None)]  # one ❤ is left
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 1
    heart(tg, store, poster, "b", on=False)
    wall.advance(HOUR)
    assert store.due_rechecks(wall(), HOUR, 10) == []
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 1  # not fetched again


def test_a_gone_thread_marks_both_posts_and_is_not_rechecked_again(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = two_watches()
    post_both(site, store, poster, cfg)
    heart(tg, store, poster, "b")
    n = len(tg.sent)
    site.deleted.add("1")
    recheck(site, store, poster, cfg, wall)
    edits = [r for r in after(tg, n) if r.method == "editMessageCaption"]
    assert sorted(r.chat_id for r in edits) == [CHAT, CHAT_B]
    assert all(caption(r).startswith(GONE) for r in edits)
    assert len([r for r in after(tg, n) if r.method == "sendMessage"]) == 1  # one notice
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert len(site.thread_requests) == 1 and len(after(tg, n)) == 3


def test_expiry_and_reactivation_touch_both_posts(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = two_watches()
    post_both(site, store, poster, cfg)
    heart(tg, store, poster, "a")
    site.threads[0]["isExpired"] = True
    n = len(tg.sent)
    recheck(site, store, poster, cfg, wall)
    first = after(tg, n)
    assert [caption(r).startswith(EXPIRED) for r in first if r.method == "editMessageCaption"] == [True, True]
    assert len([r for r in first if r.method == "sendMessage"]) == 1  # one notice for the Thread
    site.threads[0]["isExpired"] = False
    wall.advance(HOUR)
    n = len(tg.sent)
    recheck(site, store, poster, cfg, wall)
    sent = after(tg, n)
    assert sorted(r.chat_id for r in sent if r.method == "editMessageCaption") == [CHAT, CHAT_B]
    [reply] = [r for r in sent if r.method == "sendMessage"]  # one notice, not one per Post
    assert body(reply)["text"] == f"Ein Deal\n{AVAILABLE_AGAIN}"


def test_a_paused_or_removed_watchs_post_is_still_edited_in_its_own_chat(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = two_watches()
    post_both(site, store, poster, cfg)
    heart(tg, store, poster, "a")
    site.threads[0].update(title="Neuer Titel")
    n = len(tg.sent)
    only_a = Config((cfg.watches[0],), recheck_interval=HOUR, admin_chat_id=99)  # "b" is not configured
    report = recheck(site, store, poster, only_a, wall)
    assert report.checked == 1 and len(site.thread_requests) == 1
    assert sorted(r.chat_id for r in after(tg, n)) == [CHAT, CHAT_B]  # both Posts, in their chats


def test_a_thread_whose_every_watch_is_gone_is_still_followed_and_edited(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = two_watches()
    post_both(site, store, poster, cfg)
    heart(tg, store, poster, "a")
    site.threads[0].update(title="Neuer Titel")
    n = len(tg.sent)
    nobody = Config((), recheck_interval=HOUR, admin_chat_id=99)
    report = recheck(site, store, poster, nobody, wall)
    assert report.checked == 1
    assert sorted(r.chat_id for r in after(tg, n)) == [CHAT, CHAT_B]
    assert store.due_rechecks(wall(), 0, 10) != []  # still followed


def test_a_hearted_thread_without_a_mapped_post_is_marked_checked(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = two_watches()
    post_both(site, store, poster, cfg)
    heart(tg, store, poster, "a")
    with store._db:  # noqa: SLF001
        store._db.execute("DELETE FROM messages")  # noqa: SLF001
        store._db.execute("DELETE FROM posts")  # noqa: SLF001
    n = len(tg.sent)
    report = recheck(site, store, poster, cfg, wall)
    assert after(tg, n) == [] and report.checked == 0
    assert store.due_rechecks(wall(), HOUR, 10) == []  # marked checked, not retried at once


def test_forgetting_a_watch_while_keeping_followed_keeps_the_hearted_posts(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = two_watches()
    post_both(site, store, poster, cfg)
    heart(tg, store, poster, "a")
    forget_mydealz_watch(store._db, "b", keep_followed=True)  # noqa: SLF001
    gone = post_key(removed_watch("b"), "1")  # filed under a name no Watch can have
    assert store.posts.posts_of_item(SOURCE, "1") == [gone, post_key("a", "1")]
    assert store.due_rechecks(wall(), 0, 10) != []
    forget_mydealz_watch(store._db, "b")  # noqa: SLF001 - a Watch of that name has nothing left
    assert store.posts.posts_of_item(SOURCE, "1") == [gone, post_key("a", "1")]


def test_the_resync_agrees_with_the_message_map_by_thread(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = two_watches()
    post_both(site, store, poster, cfg)
    row = store.posts.messages(post_key("b", "1"))[0]
    store.posts.set_hearted(row.chat_id, row.message_id, True)  # given while the Source was off
    store.resync_hearts()
    assert store.due_rechecks(wall(), HOUR, 10) == [("1", None)]
    store.posts.set_hearted(row.chat_id, row.message_id, False)
    store.resync_hearts()
    assert store.due_rechecks(wall(), HOUR, 10) == []


def test_per_watch_hearts_merge_into_one_entry_per_thread_when_the_state_file_opens(tmp_path: Path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE md_hearted (
            watch_name TEXT NOT NULL, thread_id TEXT NOT NULL, hearted INTEGER NOT NULL,
            last_check REAL, expired_since REAL, stopped INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (watch_name, thread_id));
        -- 1: hearted in both Watches; 2: only in "a"; 3: un-hearted in both; 4: stopped in "b"
        INSERT INTO md_hearted VALUES ('a', '1', 1, 100.0, NULL, 0);
        INSERT INTO md_hearted VALUES ('b', '1', 1, 50.0, 40.0, 0);
        INSERT INTO md_hearted VALUES ('a', '2', 1, NULL, NULL, 0);
        INSERT INTO md_hearted VALUES ('b', '2', 0, 10.0, NULL, 0);
        INSERT INTO md_hearted VALUES ('a', '3', 0, 10.0, NULL, 0);
        INSERT INTO md_hearted VALUES ('b', '3', 0, 10.0, NULL, 0);
        INSERT INTO md_hearted VALUES ('a', '4', 1, 10.0, NULL, 0);
        INSERT INTO md_hearted VALUES ('b', '4', 1, 10.0, 5.0, 1);
        """
    )
    db.commit()
    db.close()
    store = Store(path)
    rows = store._db.execute(
        "SELECT thread_id, hearted, last_check, expired_since, stopped FROM md_hearted "
        "ORDER BY thread_id").fetchall()
    assert rows == [
        ("1", 1, 50.0, 40.0, 0),  # the earliest check is the one that was due first
        ("2", 1, None, None, 0),  # never checked in "a": due now
        ("3", 0, 10.0, None, 0),
        ("4", 1, 10.0, 5.0, 1),  # stopped in one Watch: no longer re-checked
    ]
    store.close()
    Store(path).close()  # opening it again changes nothing
    again = sqlite3.connect(path)
    assert again.execute("SELECT COUNT(*) FROM md_hearted").fetchone()[0] == 4
    again.close()


def test_forgetting_a_watch_keeps_a_followed_thread_another_watch_posted(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = two_watches()
    post_both(site, store, poster, cfg)
    heart(tg, store, poster, "b")
    forget_mydealz_watch(store._db, "a")
    store._db.commit()
    assert store.due_rechecks(wall(), HOUR, 10) == [("1", None)]
    assert store.posts.posts_of_item(SOURCE, "1") == [post_key("b", "1")]
    forget_mydealz_watch(store._db, "b")
    store._db.commit()
    assert store.due_rechecks(wall(), HOUR, 10) == []  # no Watch posted it any more


def test_renaming_a_watch_keeps_its_thread_followed_and_its_post_edited(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = two_watches()
    post_both(site, store, poster, cfg)
    heart(tg, store, poster, "a")
    rename_mydealz_watch(store._db, "a", "c")
    store._db.commit()
    renamed = Config(
        (Watch("c", CHAT, MatchRule(), True), Watch("b", CHAT_B, MatchRule(), True)),
        recheck_interval=HOUR, admin_chat_id=99,
    )
    site.threads[0].update(title="Neuer Titel")
    n = len(tg.sent)
    report = recheck(site, store, poster, renamed, wall)
    assert report.checked == 1 and len(site.thread_requests) == 1
    assert sorted(r.chat_id for r in after(tg, n)) == [CHAT, CHAT_B]
