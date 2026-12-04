"""SQLite state: the Threads seen, and which Watch has dealt with which Thread.

The Telegram side of a sent Post (Message map, send progress, hearts) lives in tgpost's
`PostStore`, in the same file."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from .models import Thread


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | str) -> None:
        self._db = sqlite3.connect(str(path), timeout=30.0)
        self._db.execute("PRAGMA journal_mode=WAL")  # no-op for :memory:
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS md_threads (
                thread_id TEXT PRIMARY KEY,
                data TEXT NOT NULL,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS md_watches (
                watch_name TEXT PRIMARY KEY,
                seeded_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS md_thread_watch (
                watch_name TEXT NOT NULL,
                thread_id TEXT NOT NULL,
                matched INTEGER NOT NULL,
                notified INTEGER NOT NULL,
                PRIMARY KEY (watch_name, thread_id)
            );
            """
        )
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def save_thread(self, thread: Thread) -> None:
        now = _now()
        self._db.execute(
            """
            INSERT INTO md_threads (thread_id, data, first_seen, last_seen)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (thread_id) DO UPDATE SET data = excluded.data, last_seen = excluded.last_seen
            """,
            (thread.thread_id, json.dumps(asdict(thread)), now, now),
        )
        self._db.commit()

    def is_seeded(self, watch_name: str) -> bool:
        return self._db.execute(
            "SELECT 1 FROM md_watches WHERE watch_name = ?", (watch_name,)
        ).fetchone() is not None

    def mark_seeded(self, watch_name: str) -> None:
        self._db.execute(
            "INSERT OR IGNORE INTO md_watches (watch_name, seeded_at) VALUES (?, ?)",
            (watch_name, _now()),
        )
        self._db.commit()

    def handled(self, watch_name: str, thread_id: str) -> bool:
        """The Watch has already decided about this Thread (posted it, or passed on it)."""
        return self._db.execute(
            "SELECT 1 FROM md_thread_watch WHERE watch_name = ? AND thread_id = ?",
            (watch_name, thread_id),
        ).fetchone() is not None

    def record(self, watch_name: str, thread_id: str, *, matched: bool, notified: bool) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO md_thread_watch (watch_name, thread_id, matched, notified) "
            "VALUES (?, ?, ?, ?)",
            (watch_name, thread_id, int(matched), int(notified)),
        )
        self._db.commit()
