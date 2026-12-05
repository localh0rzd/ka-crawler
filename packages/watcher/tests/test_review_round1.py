"""Review round 1 of the Hearted chat: whole-Watch changes must not lose, adopt or judge the
Hearted items a removed Watch left followed."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from tgpost import PostStore, removed_watch
from tgpost.testing import FakeTelegram

from watcher.state import StateError, followed_count, forget_watch_state, rename_watch_state
from watcher.testing import wait_until
from watcher.watchstore import WatchStore

from .test_admin import KA, MD
from .test_live import Sources
from .test_orchestrator import CHAT, Running
from .test_pause_remove import followed_threads, press, seed_mydealz, state_rows, texts


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    return path


def test_renaming_a_watch_keeps_the_threads_a_removed_watch_left_followed(db: Path):
    seed_mydealz(db, "tv")  # the Thread t1 is Hearted; "other" has a Post too
    forget_watch_state(db, "mydealz", "tv")  # removed: t1 stays followed
    assert followed_count(db, "mydealz") == 1
    rename_watch_state(db, "mydealz", "tech", "gadgets")  # forgets whatever "gadgets" had
    assert followed_count(db, "mydealz") == 1
    assert followed_threads(db) == ["t1"]


def test_renaming_onto_the_name_of_a_removed_watch_leaves_its_followed_thread_alone(db: Path):
    seed_mydealz(db, "tv")
    forget_watch_state(db, "mydealz", "tv")
    rename_watch_state(db, "mydealz", "tech", "tv")  # "tv" is free again
    assert followed_threads(db) == ["t1"]
    kept = state_rows(db, removed_watch("tv"))
    assert (kept["posts"], kept["messages"]) == (1, 1)  # its Post is still there, as the ghost
    assert state_rows(db, "tv")["messages"] == 0  # the new "tv" did not adopt it


def test_a_new_watch_of_a_removed_ones_name_does_not_adopt_its_posts(db: Path):
    seed_mydealz(db, "tv")
    forget_watch_state(db, "mydealz", "tv")
    with pytest.raises(StateError):
        rename_watch_state(db, "mydealz", "nope", "x")
    con = sqlite3.connect(db)
    try:
        posts = PostStore(con)
        assert [k.watch for k in posts.posts_of_item("mydealz", "t1")] == [removed_watch("tv")]
    finally:
        con.close()


def test_a_heart_waiting_for_its_source_survives_the_removal_of_its_watch(tg: FakeTelegram, db: Path):
    """Review round 1, finding 9: Hearted belongs to the item, so a heart read under a Watch that is
    then removed (its item stays followed) is still handed to the Source."""
    seed_mydealz(db, "tv")
    sources = Sources()
    with Running([], tg, db, source_builder=sources):
        tg.heart(CHAT, 701, on=False, user=3)
        wait_until(lambda: _hearted(db) == 0)
        press(tg, "rmyes", "mydealz", "tv")
        wait_until(lambda: bool(texts(tg)))
        wait_until(lambda: "mydealz" in sources.made and bool(sources.made["mydealz"].hearts))
    assert [h.hearted for h in sources.made["mydealz"].hearts] == [False]


def _hearted(db: Path) -> int:
    con = sqlite3.connect(db)
    try:
        return int(con.execute("SELECT hearted FROM messages WHERE message_id = 701").fetchone()[0])
    finally:
        con.close()
