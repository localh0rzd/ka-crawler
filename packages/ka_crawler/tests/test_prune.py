"""Forgetting listings not seen for a long time."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tgpost import PostKey, SendProgress

from ka_crawler.posting import SOURCE
from ka_crawler.store import REJECTED_RETENTION_DAYS, SEEDED_RETENTION_DAYS, Store

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def add(db: sqlite3.Connection, ad_id: str, days: float, *, matched: int | None = 0,
        notified: int = 0, watched: int = 0) -> None:
    seen = (NOW - timedelta(days=days)).isoformat(timespec="seconds")
    db.execute(
        "INSERT INTO listings (search_name, ad_id, teaser_hash, matched, notified, first_seen, "
        "last_seen) VALUES ('s', ?, 'h', ?, ?, ?, ?)",
        (ad_id, matched, notified, seen, seen))
    if watched:
        db.execute("INSERT INTO ka_hearted (ad_id) VALUES (?)", (ad_id,))
    db.commit()


def ids(db: sqlite3.Connection) -> set[str]:
    return {r[0] for r in db.execute("SELECT ad_id FROM listings")}


def open_store(path: Path) -> Store:
    store = Store(path)
    store._db.execute("DELETE FROM housekeeping")
    store._db.commit()
    return store


def test_old_rejected_listings_go_and_recent_ones_stay(tmp_path: Path) -> None:
    store = open_store(tmp_path / "s.db")
    add(store._db, "old", REJECTED_RETENTION_DAYS + 1)
    add(store._db, "recent", REJECTED_RETENTION_DAYS - 1)
    add(store._db, "newest", 0)
    assert store.prune_if_due(NOW) == 1
    assert ids(store._db) == {"recent", "newest"}


def test_matched_notified_watched_and_posted_listings_stay(tmp_path: Path) -> None:
    store = open_store(tmp_path / "s.db")
    db = store._db
    ancient = SEEDED_RETENTION_DAYS + 50
    add(db, "matched", ancient, matched=1)
    add(db, "notified", ancient, matched=0, notified=1)
    add(db, "watched", ancient, watched=1)
    add(db, "has-post", ancient)
    add(db, "has-messages", ancient)
    add(db, "plain", ancient)
    add(db, "newest", 0)
    store.posts.save_progress(PostKey(SOURCE, "s", "has-post"), SendProgress(chunks_sent=1))
    db.execute(
        "INSERT INTO messages (chat_id, message_id, source, watch, item_id, role, pos) "
        "VALUES (1, 1, ?, 's', 'has-messages', 'desc', 0)", (SOURCE,))
    db.commit()
    store.prune_if_due(NOW)
    assert ids(db) == {"matched", "notified", "watched", "has-post", "has-messages", "newest"}


def test_seeded_listings_stay_longer_than_rejected_ones(tmp_path: Path) -> None:
    store = open_store(tmp_path / "s.db")
    add(store._db, "seeded", REJECTED_RETENTION_DAYS + 10, matched=None)
    add(store._db, "seeded-ancient", SEEDED_RETENTION_DAYS + 10, matched=None)
    add(store._db, "newest", 0)
    store.prune_if_due(NOW)
    assert ids(store._db) == {"seeded", "newest"}


def test_runs_at_most_once_per_period(tmp_path: Path) -> None:
    store = open_store(tmp_path / "s.db")
    add(store._db, "old1", REJECTED_RETENTION_DAYS + 1)
    add(store._db, "newest", 0)
    assert store.prune_if_due(NOW) == 1
    add(store._db, "old2", REJECTED_RETENTION_DAYS + 1)
    assert store.prune_if_due(NOW + timedelta(hours=23)) == 0
    assert store.prune_if_due(NOW + timedelta(hours=25)) == 1
    assert ids(store._db) == {"newest"}


def test_the_wal_file_is_limited(tmp_path: Path) -> None:
    store = Store(tmp_path / "s.db")
    assert store._db.execute("PRAGMA journal_size_limit").fetchone()[0] == 1024 * 1024
