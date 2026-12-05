"""SQLite state: which listings were seen / matched / notified per search.

The Telegram side of a sent listing (Message map, send progress, hearts) lives in tgpost's
`PostStore`, on the same connection (`Store.posts`)."""

from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tgpost import (
    PostKey, PostStore, due, forget_watch, limit_wal, post_exists_sql, rename_watch, tables_exist,
    truncate_wal,
)

from .posting import SOURCE, post_key

log = logging.getLogger(__name__)

# Pruning (see `Store.prune`). `last_seen` is only refreshed when a listing is saved, not each time
# it shows on a result page, so these are generous: a rejected listing is judged again if it comes
# back (harmless); a seeded one (matched NULL) would be POSTED if it came back, so it stays much
# longer. Listings that matched, were notified or are watched are never pruned.
REJECTED_RETENTION_DAYS = 90
SEEDED_RETENTION_DAYS = 365
PRUNE_PERIOD_S = 24 * 3600.0


@dataclass(frozen=True)
class Record:
    search_name: str
    ad_id: str
    teaser_hash: str
    desc_hash: str | None
    matched: bool | None  # None = never evaluated (seeded)
    notified: bool
    url: str | None = None  # listing page, so a recheck needs no search results page
    watched: bool = False  # a message of the post was hearted: re-fetch every cycle


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | str) -> None:
        self._db = sqlite3.connect(str(path), timeout=30.0)
        self._db.execute("PRAGMA journal_mode=WAL")  # no-op for :memory:
        limit_wal(self._db)
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS searches (
                search_name TEXT PRIMARY KEY,
                seeded_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ka_quiet (
                search_name TEXT PRIMARY KEY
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
        columns = self._columns("listings")
        if "watched" not in columns:  # databases created before posted listings were updated
            self._db.execute("BEGIN IMMEDIATE")  # another opener may be migrating: wait, re-check
            try:
                if "watched" not in self._columns("listings"):
                    self._db.execute("ALTER TABLE listings ADD COLUMN url TEXT")
                    self._db.execute(
                        "ALTER TABLE listings ADD COLUMN watched INTEGER NOT NULL DEFAULT 0")
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
            columns = self._columns("listings")
        self.posts = PostStore(self._db, legacy_source=SOURCE)
        if columns & {"album_sent", "chunks_sent", "post_ids"}:  # send progress used to be kept here
            self._move_progress_to_posts()
        self._db.commit()
        self._next_prune_check = 0.0
        self.prune_if_due()  # at most once a day, however often the Store is opened

    def prune_if_due(self, now: datetime | None = None) -> int:
        """`prune`, at most once per PRUNE_PERIOD_S (kept in the state file); returns how many
        listings were deleted (0 when not due)."""
        stamp = now or datetime.now(UTC)
        if not due(self._db, "ka_prune", PRUNE_PERIOD_S, stamp.timestamp):
            return 0
        return self.prune(stamp)

    def prune(self, now: datetime | None = None) -> int:
        """Delete listings not saved for REJECTED_RETENTION_DAYS (judged and rejected,
        `matched = 0`) or SEEDED_RETENTION_DAYS (seeded, `matched` NULL), measured from the newest
        `last_seen` when that is older than `now` (the service was off). Never one that matched, was
        notified or is watched, or has a Post (`posts` / `messages` rows)."""
        at = now or datetime.now(UTC)
        newest = self._db.execute("SELECT MAX(last_seen) FROM listings").fetchone()[0]
        if newest is None:
            return 0
        try:
            reference = min(at, datetime.fromisoformat(newest))
        except ValueError:  # not a time this code wrote: leave the table alone
            return 0
        rejected = (reference - timedelta(days=REJECTED_RETENTION_DAYS)).isoformat(timespec="seconds")
        seeded = (reference - timedelta(days=SEEDED_RETENTION_DAYS)).isoformat(timespec="seconds")
        post = ""
        params: list[object] = [rejected, seeded]
        if tables_exist(self._db, "posts", "messages"):
            post = " AND NOT " + post_exists_sql("listings", "search_name", "ad_id")
            params += [SOURCE, SOURCE]
        cur = self._db.execute(
            "DELETE FROM listings WHERE watched = 0 AND notified = 0 AND matched IS NOT 1 "
            "AND ((matched = 0 AND last_seen < ?) OR (matched IS NULL AND last_seen < ?))" + post,
            params,
        )
        deleted = cur.rowcount
        self._db.commit()
        if deleted:
            log.info("kleinanzeigen: forgot %d listings not seen for a long time", deleted)
            truncate_wal(self._db)
        return deleted

    def _columns(self, table: str) -> set[str]:
        return {row[1] for row in self._db.execute(f"PRAGMA table_info({table})")}

    def _move_progress_to_posts(self) -> None:
        """Databases from before tgpost kept the send progress of a listing in `listings`
        (album_sent, chunks_sent, post_ids); it is Telegram state and now lives in the Post
        store. Copy it over, then drop the columns. One transaction, so an interruption leaves the old columns intact and it runs again."""
        have = self._columns("listings")
        wanted = ("album_sent", "chunks_sent", "post_ids")
        select = ", ".join(c if c in have else "NULL" for c in wanted)
        rows = self._db.execute(f"SELECT search_name, ad_id, {select} FROM listings").fetchall()
        self._db.commit()
        self._db.execute("BEGIN")  # copy and drops together: a crash leaves nothing half-moved
        try:
            for row in rows:
                search_name, ad_id, album_sent, chunks_sent, post_ids = row
                if not (album_sent or chunks_sent or post_ids):
                    continue
                self.posts.set_progress(
                    post_key(search_name, ad_id), bool(album_sent), chunks_sent or 0,
                    tuple(int(x) for x in post_ids.split(",")) if post_ids else (),
                    commit=False,
                )
            for column in wanted:
                if column in have:
                    self._db.execute(f"ALTER TABLE listings DROP COLUMN {column}")
        except BaseException:
            self._db.rollback()
            raise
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
        self._db.execute("DELETE FROM ka_quiet WHERE search_name = ?", (search_name,))
        self._db.commit()

    def is_quiet(self, search_name: str) -> bool:
        """The next seeding is silent, `backfill` or not (set by `reseed`, cleared when the
        search is seeded). Kept in the state file so a restart in between does not lose it."""
        return self._db.execute(
            "SELECT 1 FROM ka_quiet WHERE search_name = ?", (search_name,)
        ).fetchone() is not None

    def reseed(self, search_name: str) -> None:
        """Forget what the search has seen, so its next scan seeds it again like a first run.
        Hearted listings keep their record: they are still re-checked and keep their Post.

        A search whose first run is not finished (an interrupted backfill) is not quiet: its
        backfill goes on under the new settings. It keeps the listings it already sent (or
        started to send), which must not be posted again; the ones it only judged are judged
        again."""
        seeded = self.is_seeded(search_name)
        self._db.execute("DELETE FROM searches WHERE search_name = ?", (search_name,))
        if seeded:
            self._db.execute(
                "DELETE FROM listings WHERE search_name = ? AND watched = 0", (search_name,))
            self._db.execute(
                "INSERT OR IGNORE INTO ka_quiet (search_name) VALUES (?)", (search_name,))
        else:
            self._db.execute(
                "DELETE FROM listings WHERE search_name = ? AND watched = 0 AND notified = 0 "
                "AND matched IS NOT 1", (search_name,))
        self._db.commit()

    def get(self, search_name: str, ad_id: str) -> Record | None:
        row = self._db.execute(
            "SELECT teaser_hash, desc_hash, matched, notified, url, watched FROM listings "
            "WHERE search_name = ? AND ad_id = ?",
            (search_name, ad_id),
        ).fetchone()
        if row is None:
            return None
        return Record(
            search_name, ad_id, row[0], row[1],
            None if row[2] is None else bool(row[2]), bool(row[3]),
            row[4], bool(row[5]),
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
        url: str | None = None,
    ) -> None:
        """Upsert a record. `url` left as None keeps its stored value."""
        if time.monotonic() >= self._next_prune_check:
            self._next_prune_check = time.monotonic() + PRUNE_PERIOD_S / 24
            self.prune_if_due()
        now = _now()
        self._db.execute(
            """
            INSERT INTO listings (search_name, ad_id, teaser_hash, desc_hash, matched,
                                  notified, first_seen, last_seen, notified_at, url)
            VALUES (:search, :ad, :teaser, :desc, :matched, :notified, :now, :now, :notified_at,
                    :url)
            ON CONFLICT (search_name, ad_id) DO UPDATE SET
                teaser_hash = excluded.teaser_hash,
                desc_hash = excluded.desc_hash,
                matched = excluded.matched,
                notified = excluded.notified,
                last_seen = excluded.last_seen,
                notified_at = COALESCE(excluded.notified_at, notified_at),
                url = COALESCE(:url, url)
            """,
            {
                "search": search_name, "ad": ad_id, "teaser": teaser_hash, "desc": desc_hash,
                "matched": None if matched is None else int(matched),
                "notified": int(notified), "now": now,
                "notified_at": now if notified else None,
                "url": url,
            },
        )
        self._db.commit()

    def clear_post(self, search_name: str, ad_id: str) -> None:
        """The post was deleted: forget it was sent (the listing stays watched)."""
        self.posts.clear_progress(post_key(search_name, ad_id), commit=False)
        self._db.execute(
            "UPDATE listings SET matched = 0, notified = 0 WHERE search_name = ? AND ad_id = ?",
            (search_name, ad_id),
        )
        self._db.commit()

    def on_hearted(self, key: PostKey, hearted: bool) -> None:
        """A reaction on one of the Post's messages: hearting makes the listing watched; it stops
        being watched when no message of the Post is hearted any more."""
        if key.source == SOURCE:
            self.set_watched(key.watch, key.item_id, hearted)

    def set_watched(self, search_name: str, ad_id: str, watched: bool) -> None:
        self._db.execute(
            "UPDATE listings SET watched = ? WHERE search_name = ? AND ad_id = ?",
            (int(watched), search_name, ad_id),
        )
        self._db.commit()

    def resync_watched(self) -> None:
        """Make every listing's watched flag agree with the hearts in the Message map. Hearts
        are handed over from another thread, so one that was recorded just before a crash may
        not have reached `listings`; this repairs it at start. A listing without map rows (its Post
        was deleted) keeps its flag."""
        self._db.execute(
            """
            UPDATE listings SET watched = EXISTS (
                SELECT 1 FROM messages m WHERE m.source = ? AND m.watch = listings.search_name
                AND m.item_id = listings.ad_id AND m.hearted = 1
            ) WHERE EXISTS (
                SELECT 1 FROM messages m WHERE m.source = ? AND m.watch = listings.search_name
                AND m.item_id = listings.ad_id
            )
            """,
            (SOURCE, SOURCE),
        )
        self._db.commit()

    def watched(self, search_name: str) -> list[Record]:
        ids = self._db.execute(
            "SELECT ad_id FROM listings WHERE search_name = ? AND watched = 1 ORDER BY ad_id",
            (search_name,),
        ).fetchall()
        records = (self.get(search_name, row[0]) for row in ids)
        return [r for r in records if r is not None]


def _table_exists(db: sqlite3.Connection, table: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone() is not None


def forget_search(db: sqlite3.Connection, name: str) -> None:
    """Delete everything stored for the search, Posts included (their Telegram messages stay).
    Part of a larger transaction: does not commit."""
    if _table_exists(db, "searches"):
        db.execute("DELETE FROM searches WHERE search_name = ?", (name,))
        db.execute("DELETE FROM listings WHERE search_name = ?", (name,))
    if _table_exists(db, "ka_quiet"):
        db.execute("DELETE FROM ka_quiet WHERE search_name = ?", (name,))
    forget_watch(db, SOURCE, name)


def rename_search(db: sqlite3.Connection, old: str, new: str) -> None:
    """Move everything stored for the search to its new name. Does not commit."""
    if _table_exists(db, "searches"):
        db.execute("UPDATE searches SET search_name = ? WHERE search_name = ?", (new, old))
        db.execute("UPDATE listings SET search_name = ? WHERE search_name = ?", (new, old))
    if _table_exists(db, "ka_quiet"):
        db.execute("UPDATE ka_quiet SET search_name = ? WHERE search_name = ?", (new, old))
    rename_watch(db, SOURCE, old, new)
