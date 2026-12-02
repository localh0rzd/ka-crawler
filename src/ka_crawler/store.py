"""SQLite state: which listings were seen / matched / notified per search."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass(frozen=True)
class Record:
    search_name: str
    ad_id: str
    teaser_hash: str
    desc_hash: str | None
    matched: bool | None  # None = never evaluated (seeded)
    notified: bool
    album_sent: bool = False  # partial send progress: album/header already delivered
    chunks_sent: int = 0  # description chunks already delivered


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | str) -> None:
        self._db = sqlite3.connect(str(path))
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS searches (
                search_name TEXT PRIMARY KEY,
                seeded_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS listings (
                search_name TEXT NOT NULL,
                ad_id TEXT NOT NULL,
                teaser_hash TEXT NOT NULL,
                desc_hash TEXT,
                matched INTEGER,
                notified INTEGER NOT NULL DEFAULT 0,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                notified_at TEXT,
                PRIMARY KEY (search_name, ad_id)
            );
            """
        )
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(listings)")}
        if "album_sent" not in columns:  # databases created before partial-send tracking
            self._db.execute("ALTER TABLE listings ADD COLUMN album_sent INTEGER NOT NULL DEFAULT 0")
            self._db.execute("ALTER TABLE listings ADD COLUMN chunks_sent INTEGER NOT NULL DEFAULT 0")
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def is_seeded(self, search_name: str) -> bool:
        row = self._db.execute(
            "SELECT 1 FROM searches WHERE search_name = ?", (search_name,)
        ).fetchone()
        return row is not None

    def mark_seeded(self, search_name: str) -> None:
        self._db.execute(
            "INSERT OR IGNORE INTO searches (search_name, seeded_at) VALUES (?, ?)",
            (search_name, _now()),
        )
        self._db.commit()

    def get(self, search_name: str, ad_id: str) -> Record | None:
        row = self._db.execute(
            "SELECT teaser_hash, desc_hash, matched, notified, album_sent, chunks_sent "
            "FROM listings "
            "WHERE search_name = ? AND ad_id = ?",
            (search_name, ad_id),
        ).fetchone()
        if row is None:
            return None
        return Record(
            search_name, ad_id, row[0], row[1],
            None if row[2] is None else bool(row[2]), bool(row[3]),
            bool(row[4]), row[5],
        )

    def save(
        self,
        search_name: str,
        ad_id: str,
        *,
        teaser_hash: str,
        desc_hash: str | None,
        matched: bool | None,
        notified: bool,
        album_sent: bool | None = None,
        chunks_sent: int | None = None,
    ) -> None:
        """Upsert a record. `album_sent` / `chunks_sent` left as None keep their stored value."""
        now = _now()
        self._db.execute(
            """
            INSERT INTO listings (search_name, ad_id, teaser_hash, desc_hash, matched,
                                  notified, first_seen, last_seen, notified_at,
                                  album_sent, chunks_sent)
            VALUES (:search, :ad, :teaser, :desc, :matched, :notified, :now, :now, :notified_at,
                    COALESCE(:album, 0), COALESCE(:chunks, 0))
            ON CONFLICT (search_name, ad_id) DO UPDATE SET
                teaser_hash = excluded.teaser_hash,
                desc_hash = excluded.desc_hash,
                matched = excluded.matched,
                notified = excluded.notified,
                last_seen = excluded.last_seen,
                notified_at = COALESCE(excluded.notified_at, notified_at),
                album_sent = COALESCE(:album, album_sent),
                chunks_sent = COALESCE(:chunks, chunks_sent)
            """,
            {
                "search": search_name, "ad": ad_id, "teaser": teaser_hash, "desc": desc_hash,
                "matched": None if matched is None else int(matched),
                "notified": int(notified), "now": now,
                "notified_at": now if notified else None,
                "album": None if album_sent is None else int(album_sent),
                "chunks": chunks_sent,
            },
        )
        self._db.commit()
