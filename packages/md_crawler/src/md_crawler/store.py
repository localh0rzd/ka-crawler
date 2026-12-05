"""SQLite state: the Threads seen, and which Watch has dealt with which Thread.

The Telegram side of a sent Post (Message map, send progress, hearts) lives in tgpost's
`PostStore`, in the same file."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Collection
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tgpost import (
    PostKey, due, forget_watch, limit_wal, post_exists_sql, rename_watch, tables_exist, truncate_wal,
)

from .models import Thread
from .posting import SOURCE

log = logging.getLogger(__name__)


# Pruning (see `Store.prune_if_due`). A Thread not seen on any list page for this long is
# forgotten, with its `md_thread_watch` rows. /alles pages newest first and /hot is the last days,
# so a Thread this old does not come back.
RETENTION_DAYS = 30
# A Thread some Watch posted keeps its row longer even when its Post is gone (deleted or marked
# gone): if it did come back it would be posted again, so the margin is generous.
NOTIFIED_RETENTION_DAYS = 180
PRUNE_PERIOD_S = 24 * 3600.0


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | str) -> None:
        self.warned_groups: set[tuple[str, str]] = set()  # (watch, group name) already warned about
        self._db = sqlite3.connect(str(path), timeout=30.0)
        self._db.execute("PRAGMA journal_mode=WAL")  # no-op for :memory:
        limit_wal(self._db)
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
            CREATE TABLE IF NOT EXISTS md_quiet (
                watch_name TEXT PRIMARY KEY
            );
            CREATE TABLE IF NOT EXISTS md_thread_watch (
                watch_name TEXT NOT NULL,
                thread_id TEXT NOT NULL,
                matched INTEGER NOT NULL,
                notified INTEGER NOT NULL,
                PRIMARY KEY (watch_name, thread_id)
            );
            CREATE TABLE IF NOT EXISTS md_hearted (
                watch_name TEXT NOT NULL,
                thread_id TEXT NOT NULL,
                hearted INTEGER NOT NULL,
                last_check REAL,
                expired_since REAL,
                stopped INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (watch_name, thread_id)
            );
            """
        )
        self._db.commit()
        self._next_prune_check = 0.0
        self.prune_if_due()  # at most once a day, however often the Store is opened

    def prune_if_due(self, now: datetime | None = None) -> int:
        """Forget old Threads, at most once per PRUNE_PERIOD_S (kept in the state file). Returns
        how many were deleted (0 when not due). Called when the Store is opened and from
        `save_thread` (cheap check), so a long-running session prunes too."""
        stamp = now or datetime.now(UTC)
        if not due(self._db, "md_prune", PRUNE_PERIOD_S, stamp.timestamp):
            return 0
        return self.prune(stamp)

    def prune(self, now: datetime | None = None) -> int:
        """Delete the Threads (and their `md_thread_watch` rows) not seen for RETENTION_DAYS
        (NOTIFIED_RETENTION_DAYS for those a Watch posted), except Threads that are Hearted or
        have a Post (`posts` / `messages` rows). A pruned Thread that came back would be judged
        (and posted) as new. The cutoff is measured from the newest `last_seen` when that is
        older than `now` (the service was off): after a long outage the Threads from before it
        are not all thrown away. Returns the number of Threads deleted."""
        at = now or datetime.now(UTC)
        newest = self._db.execute("SELECT MAX(last_seen) FROM md_threads").fetchone()[0]
        if newest is None:
            return 0
        try:
            reference = min(at, datetime.fromisoformat(newest))
        except ValueError:  # not a time this code wrote: leave the table alone
            return 0
        cutoff = (reference - timedelta(days=RETENTION_DAYS)).isoformat(timespec="seconds")
        notified_cutoff = (
            reference - timedelta(days=NOTIFIED_RETENTION_DAYS)).isoformat(timespec="seconds")
        keep = ["EXISTS (SELECT 1 FROM md_hearted h WHERE h.thread_id = t.thread_id AND h.hearted = 1)"]
        params: list[object] = [cutoff, notified_cutoff]
        if tables_exist(self._db, "posts", "messages"):
            keep.append("EXISTS (SELECT 1 FROM posts p WHERE p.source = ? AND p.item_id = t.thread_id)")
            keep.append(
                "EXISTS (SELECT 1 FROM messages m WHERE m.source = ? AND m.item_id = t.thread_id)")
            params += [SOURCE, SOURCE]
        victims = (
            "SELECT t.thread_id FROM md_threads t WHERE t.last_seen < ? "
            "AND (t.last_seen < ? OR NOT EXISTS (SELECT 1 FROM md_thread_watch w "
            "WHERE w.thread_id = t.thread_id AND w.notified = 1)) "
            f"AND NOT ({' OR '.join(keep)})"
        )
        ids = [r[0] for r in self._db.execute(victims, params)]
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            marks = ",".join("?" * len(chunk))
            self._db.execute(f"DELETE FROM md_thread_watch WHERE thread_id IN ({marks})", chunk)
            self._db.execute(f"DELETE FROM md_threads WHERE thread_id IN ({marks})", chunk)
        self._db.commit()
        if ids:
            log.info("mydealz: forgot %d Threads not seen since %s", len(ids), cutoff)
            truncate_wal(self._db)  # the deletes made the WAL big; pages are reused by new rows
        return len(ids)

    def thread_count(self) -> int:
        return int(self._db.execute("SELECT COUNT(*) FROM md_threads").fetchone()[0])

    def seen_group_names(self) -> set[str]:
        """The group url names (lower-cased) of every Thread stored so far."""
        rows = self._db.execute(
            "SELECT DISTINCT json_extract(data, '$.group_url_name') FROM md_threads"
        ).fetchall()
        return {str(r[0]).casefold() for r in rows if r[0]}

    def close(self) -> None:
        self._db.close()

    def save_thread(self, thread: Thread) -> None:
        if time.monotonic() >= self._next_prune_check:
            self._next_prune_check = time.monotonic() + PRUNE_PERIOD_S / 24
            self.prune_if_due()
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

    def stored_group(self, thread_id: str) -> tuple[str | None, str | None]:
        """(group name, group url name) as last read from a list page, (None, None) if unknown."""
        row = self._db.execute(
            "SELECT json_extract(data, '$.group_name'), json_extract(data, '$.group_url_name') "
            "FROM md_threads WHERE thread_id = ?", (thread_id,)
        ).fetchone()
        return (row[0], row[1]) if row else (None, None)

    def stored_slug(self, thread_id: str) -> str | None:
        """The Thread's `titleSlug` as last read from a list page, None if unknown or empty."""
        row = self._db.execute(
            "SELECT json_extract(data, '$.title_slug') FROM md_threads WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()
        return (row[0] or None) if row else None

    def is_seeded(self, watch_name: str) -> bool:
        return self._db.execute(
            "SELECT 1 FROM md_watches WHERE watch_name = ?", (watch_name,)
        ).fetchone() is not None

    def mark_seeded(self, watch_name: str) -> None:
        self._db.execute(
            "INSERT OR IGNORE INTO md_watches (watch_name, seeded_at) VALUES (?, ?)",
            (watch_name, _now()),
        )
        self._db.execute("DELETE FROM md_quiet WHERE watch_name = ?", (watch_name,))
        self._db.commit()

    def is_quiet(self, watch_name: str) -> bool:
        """The next seeding is silent, `backfill` or not (set by `reseed`, cleared when the
        Watch is seeded). Kept in the state file so a restart in between does not lose it."""
        return self._db.execute(
            "SELECT 1 FROM md_quiet WHERE watch_name = ?", (watch_name,)
        ).fetchone() is not None

    def reseed(self, watch_name: str) -> None:
        """Forget what the Watch has decided, so its next cycle seeds it again like a first run.
        The Threads it posted keep their record: they are not posted again. A Watch whose first
        run is not finished (an interrupted backfill) is not made quiet: its backfill goes on
        under the new settings."""
        seeded = self.is_seeded(watch_name)
        self._db.execute("DELETE FROM md_watches WHERE watch_name = ?", (watch_name,))
        self._db.execute(
            "DELETE FROM md_thread_watch WHERE watch_name = ? AND notified = 0", (watch_name,))
        if seeded:
            self._db.execute(
                "INSERT OR IGNORE INTO md_quiet (watch_name) VALUES (?)", (watch_name,))
        self._db.commit()

    def knows_thread(self, thread_id: str) -> bool:
        """The Thread was seen on some page before."""
        return self._db.execute(
            "SELECT 1 FROM md_threads WHERE thread_id = ?", (thread_id,)
        ).fetchone() is not None

    def handled(self, watch_name: str, thread_id: str) -> bool:
        """The Watch has made its final decision about this Thread: posted it, recorded it
        silently, or turned it down on its `match` rule. A Thread that failed a list-page rule
        (price, temperature, ...) is not handled: its data changes, so it is judged again each
        time it is seen."""
        return self._db.execute(
            "SELECT 1 FROM md_thread_watch WHERE watch_name = ? AND thread_id = ? "
            "AND (matched = 1 OR notified = 1)",
            (watch_name, thread_id),
        ).fetchone() is not None

    def posted(self, watch_name: str, thread_id: str) -> bool:
        """The Watch has sent a Post for this Thread."""
        return self._db.execute(
            "SELECT 1 FROM md_thread_watch WHERE watch_name = ? AND thread_id = ? "
            "AND notified = 1", (watch_name, thread_id),
        ).fetchone() is not None

    def record(self, watch_name: str, thread_id: str, *, matched: bool, notified: bool) -> None:
        """`matched`: the Thread passed the Watch's list-page rules (so the decision is final,
        see `handled`); `notified`: it was posted."""
        self._db.execute(
            "INSERT OR REPLACE INTO md_thread_watch (watch_name, thread_id, matched, notified) "
            "VALUES (?, ?, ?, ?)",
            (watch_name, thread_id, int(matched), int(notified)),
        )
        self._db.commit()

    # ---- Hearted Threads ---------------------------------------------------------------------
    # All times are wall-clock seconds (epoch), so the schedule survives a restart.
    def on_hearted(self, key: PostKey, hearted: bool) -> None:
        """A reaction on one of the Post's messages: the Thread is re-checked while any message
        of its Post is hearted. A Thread that is no longer re-checked (deleted, expired too long)
        stays that way."""
        self._db.execute(
            "INSERT INTO md_hearted (watch_name, thread_id, hearted) VALUES (?, ?, ?) "
            "ON CONFLICT (watch_name, thread_id) DO UPDATE SET hearted = excluded.hearted",
            (key.watch, key.item_id, int(hearted)),
        )
        self._db.commit()

    def resync_hearts(self) -> None:
        """Make the hearted flags agree with the hearts in the Message map. Hearts given while
        the Source was not running are only there. Without the Telegram tables there is nothing
        to read."""
        if self._db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'messages'"
        ).fetchone() is None:
            return
        self._db.execute("UPDATE md_hearted SET hearted = 0 WHERE hearted = 1 AND NOT EXISTS ("
                         "SELECT 1 FROM messages m WHERE m.source = ? AND m.watch = md_hearted.watch_name "
                         "AND m.item_id = md_hearted.thread_id AND m.hearted = 1)", (SOURCE,))
        self._db.execute(
            "INSERT INTO md_hearted (watch_name, thread_id, hearted) "
            "SELECT DISTINCT watch, item_id, 1 FROM messages WHERE source = ? AND hearted = 1 "
            "ON CONFLICT (watch_name, thread_id) DO UPDATE SET hearted = 1",
            (SOURCE,),
        )
        self._db.commit()

    def due_rechecks(
        self, now: float, interval: float, limit: int, *, exclude: Collection[str] = ()
    ) -> list[tuple[str, str, float | None]]:
        """(watch, thread id, expired since) of up to `limit` Hearted Threads whose last check is
        `interval` seconds ago or never, longest waiting first. Not those of the Watches in
        `exclude` (paused ones)."""
        rows = self._db.execute(
            "SELECT watch_name, thread_id, expired_since FROM md_hearted "
            "WHERE hearted = 1 AND stopped = 0 AND (last_check IS NULL OR last_check <= ?) "
            f"AND watch_name NOT IN ({','.join('?' * len(exclude))}) "
            "ORDER BY COALESCE(last_check, 0), watch_name, thread_id LIMIT ?",
            (now - interval, *exclude, limit),
        ).fetchall()
        return [(r[0], r[1], r[2]) for r in rows]

    def overdue_rechecks(
        self, now: float, interval: float, *, exclude: Collection[str] = ()
    ) -> int:
        """How many Hearted Threads were last checked more than `interval` before they were due
        (never-checked ones have no schedule yet and do not count)."""
        return int(self._db.execute(
            "SELECT COUNT(*) FROM md_hearted WHERE hearted = 1 AND stopped = 0 "
            "AND last_check IS NOT NULL AND last_check <= ? "
            f"AND watch_name NOT IN ({','.join('?' * len(exclude))})",
            (now - 2 * interval, *exclude),
        ).fetchone()[0])

    def make_rechecks_due(self) -> None:
        """At service start every Hearted Thread is re-checked (in RECHECK_LIMIT-sized passes, as
        usual), however recently it was checked before. Clearing `last_check` also keeps the
        overdue warning (`overdue_rechecks` ignores NULL) from firing spuriously."""
        self._db.execute(
            "UPDATE md_hearted SET last_check = NULL WHERE hearted = 1 AND stopped = 0")
        self._db.commit()

    def stop_long_expired(self, expired_before: float) -> None:
        """No longer re-check Threads that have been Expired since `expired_before` or earlier."""
        self._db.execute(
            "UPDATE md_hearted SET stopped = 1 WHERE stopped = 0 AND expired_since IS NOT NULL "
            "AND expired_since <= ?", (expired_before,),
        )
        self._db.commit()

    def mark_checked(self, watch_name: str, thread_id: str, now: float) -> None:
        self._db.execute(
            "UPDATE md_hearted SET last_check = ? WHERE watch_name = ? AND thread_id = ?",
            (now, watch_name, thread_id),
        )
        self._db.commit()

    def set_expired_since(self, watch_name: str, thread_id: str, since: float | None) -> None:
        self._db.execute(
            "UPDATE md_hearted SET expired_since = ? WHERE watch_name = ? AND thread_id = ?",
            (since, watch_name, thread_id),
        )
        self._db.commit()

    def stop_rechecking(self, watch_name: str, thread_id: str) -> None:
        self._db.execute(
            "UPDATE md_hearted SET stopped = 1 WHERE watch_name = ? AND thread_id = ?",
            (watch_name, thread_id),
        )
        self._db.commit()


_WATCH_TABLES = ("md_watches", "md_thread_watch", "md_hearted", "md_quiet")


def _table_exists(db: sqlite3.Connection, table: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone() is not None


def forget_mydealz_watch(db: sqlite3.Connection, name: str) -> None:
    """Delete everything stored for the Watch, Posts included (their Telegram messages stay).
    The Threads themselves are shared by all Watches and stay. Part of a larger transaction:
    does not commit."""
    for table in _WATCH_TABLES:
        if _table_exists(db, table):
            db.execute(f"DELETE FROM {table} WHERE watch_name = ?", (name,))
    forget_watch(db, SOURCE, name)


def rename_mydealz_watch(db: sqlite3.Connection, old: str, new: str) -> None:
    """Move everything stored for the Watch to its new name. Does not commit."""
    for table in _WATCH_TABLES:
        if _table_exists(db, table):
            db.execute(f"UPDATE {table} SET watch_name = ? WHERE watch_name = ?", (new, old))
    rename_watch(db, SOURCE, old, new)
