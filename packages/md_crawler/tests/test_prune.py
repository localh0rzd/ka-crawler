"""Forgetting Threads not seen for a long time."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tgpost import PostKey, PostStore, SendProgress

from md_crawler.posting import SOURCE
from md_crawler.store import NOTIFIED_RETENTION_DAYS, RETENTION_DAYS, Store

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def age(days: float) -> str:
    return (NOW - timedelta(days=days)).isoformat(timespec="seconds")


def add_thread(db: sqlite3.Connection, thread_id: str, days: float) -> None:
    db.execute("INSERT INTO md_threads VALUES (?, '{}', ?, ?)", (thread_id, age(days), age(days)))
    db.execute("INSERT INTO md_thread_watch VALUES ('tv', ?, 1, 0)", (thread_id,))
    db.commit()


def ids(db: sqlite3.Connection) -> set[str]:
    return {r[0] for r in db.execute("SELECT thread_id FROM md_threads")}


def open_store(path: Path) -> Store:
    store = Store(path)
    store._db.execute("DELETE FROM housekeeping")  # opening already ran (and gated) a prune
    store._db.commit()
    return store


def test_old_threads_go_with_their_watch_rows_and_recent_ones_stay(tmp_path: Path) -> None:
    store = open_store(tmp_path / "s.db")
    db = store._db
    add_thread(db, "old", RETENTION_DAYS + 1)
    add_thread(db, "recent", RETENTION_DAYS - 1)
    add_thread(db, "newest", 0)
    assert store.prune_if_due(NOW) == 1
    assert ids(db) == {"recent", "newest"}
    assert {r[0] for r in db.execute("SELECT thread_id FROM md_thread_watch")} == {"recent", "newest"}


def test_hearted_and_posted_threads_stay(tmp_path: Path) -> None:
    store = open_store(tmp_path / "s.db")
    db = store._db
    posts = PostStore(db)
    for tid in ("hearted", "unhearted", "has-post", "has-messages", "gone"):
        add_thread(db, tid, RETENTION_DAYS + 5)
    add_thread(db, "newest", 0)
    db.execute("INSERT INTO md_hearted (watch_name, thread_id, hearted) VALUES ('tv', 'hearted', 1)")
    db.execute("INSERT INTO md_hearted (watch_name, thread_id, hearted) VALUES ('tv', 'unhearted', 0)")
    posts.save_progress(PostKey(SOURCE, "tv", "has-post"), SendProgress(chunks_sent=1))
    db.execute(
        "INSERT INTO messages (chat_id, message_id, source, watch, item_id, role, pos) "
        "VALUES (1, 1, ?, 'tv', 'has-messages', 'desc', 0)", (SOURCE,))
    db.commit()
    store.prune_if_due(NOW)
    assert ids(db) == {"hearted", "has-post", "has-messages", "newest"}


def test_a_thread_a_watch_posted_stays_much_longer(tmp_path: Path) -> None:
    store = open_store(tmp_path / "s.db")
    db = store._db
    add_thread(db, "posted", RETENTION_DAYS + 5)
    db.execute("UPDATE md_thread_watch SET notified = 1 WHERE thread_id = 'posted'")
    add_thread(db, "posted-ancient", NOTIFIED_RETENTION_DAYS + 5)
    db.execute("UPDATE md_thread_watch SET notified = 1 WHERE thread_id = 'posted-ancient'")
    add_thread(db, "newest", 0)
    store.prune_if_due(NOW)
    assert ids(db) == {"posted", "newest"}


def test_runs_at_most_once_per_period(tmp_path: Path) -> None:
    store = open_store(tmp_path / "s.db")
    db = store._db
    add_thread(db, "old1", RETENTION_DAYS + 1)
    add_thread(db, "newest", 0)
    assert store.prune_if_due(NOW) == 1
    add_thread(db, "old2", RETENTION_DAYS + 1)
    assert store.prune_if_due(NOW + timedelta(hours=23)) == 0
    assert "old2" in ids(db)
    assert store.prune_if_due(NOW + timedelta(hours=25)) == 1
    assert ids(db) == {"newest"}


def test_the_gate_survives_reopening_the_file(tmp_path: Path) -> None:
    path = tmp_path / "s.db"
    with closing(Store(path)) as first:  # opening prunes (nothing) and records the run
        add_thread(first._db, "old", RETENTION_DAYS + 400)
    with closing(Store(path)) as second:
        assert "old" in ids(second._db)  # not due again so soon


def test_after_a_long_outage_the_cutoff_follows_the_newest_thread(tmp_path: Path) -> None:
    store = open_store(tmp_path / "s.db")
    db = store._db
    add_thread(db, "before-outage-1", 200)
    add_thread(db, "before-outage-2", 210)
    add_thread(db, "very-old", 260)
    store.prune_if_due(NOW)  # nothing was seen for 200 days: not everything is thrown away
    assert "before-outage-1" in ids(db)
    assert "very-old" not in ids(db)


def test_the_wal_file_is_limited(tmp_path: Path) -> None:
    store = Store(tmp_path / "s.db")
    assert store._db.execute("PRAGMA journal_size_limit").fetchone()[0] == 1024 * 1024
