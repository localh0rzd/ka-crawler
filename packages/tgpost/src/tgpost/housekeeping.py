"""Upkeep of the shared SQLite state file: a bounded WAL, "at most once per period" gates, and
the check whether a Post (a `posts` or `messages` row) still exists for an item."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable

WAL_SIZE_LIMIT = 1024 * 1024  # bytes the -wal file is truncated to after a checkpoint


def limit_wal(db: sqlite3.Connection) -> None:
    """Keep the -wal file small. Without a limit SQLite leaves it at its largest size forever (it
    only reuses it), which can be bigger than the database. The limit is per connection and
    takes effect when the WAL is reset after a checkpoint. A no-op for :memory:."""
    db.execute(f"PRAGMA journal_size_limit = {WAL_SIZE_LIMIT}")


def truncate_wal(db: sqlite3.Connection) -> None:
    """Checkpoint and cut the -wal file to zero (best effort: with readers active it is not
    done)."""
    try:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    except sqlite3.OperationalError:
        pass


def due(
    db: sqlite3.Connection, task: str, period: float, now: Callable[[], float] = time.time
) -> bool:
    """True, and recorded as run, when `task` has not run for `period` seconds (state kept in the
    file, so restarts do not reset it). Commits."""
    db.execute("CREATE TABLE IF NOT EXISTS housekeeping (task TEXT PRIMARY KEY, last_run REAL NOT NULL)")
    at = now()
    row = db.execute("SELECT last_run FROM housekeeping WHERE task = ?", (task,)).fetchone()
    if row is not None and 0 <= at - row[0] < period:
        db.commit()
        return False
    db.execute(
        "INSERT INTO housekeeping (task, last_run) VALUES (?, ?) "
        "ON CONFLICT (task) DO UPDATE SET last_run = excluded.last_run", (task, at))
    db.commit()
    return True


def post_exists_sql(table_alias: str, watch_col: str, item_col: str) -> str:
    """SQL condition (for `WHERE NOT (...)`) that the item has a Post of Source `?`: the Source
    name is the one parameter. Needs the `posts` and `messages` tables."""
    return (
        "(EXISTS (SELECT 1 FROM posts p WHERE p.source = ? "
        f"AND p.watch = {table_alias}.{watch_col} AND p.item_id = {table_alias}.{item_col}) "
        "OR EXISTS (SELECT 1 FROM messages m WHERE m.source = ? "
        f"AND m.watch = {table_alias}.{watch_col} AND m.item_id = {table_alias}.{item_col}))"
    )


def tables_exist(db: sqlite3.Connection, *tables: str) -> bool:
    return all(
        db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (t,)).fetchone()
        for t in tables
    )
