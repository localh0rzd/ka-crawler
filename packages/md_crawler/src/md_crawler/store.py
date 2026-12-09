"""SQLite state: the Threads seen, and which Watch has dealt with which Thread.

The Telegram side of a sent Post (Message map, send progress, hearts) lives in tgpost's
`PostStore`, in the same file."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tgpost import (
    COPY_WATCH_PREFIX, PostKey, copy_message_sql, PostStore, due, forget_watch, limit_wal, post_exists_sql, rename_watch, tables_exist, truncate_wal,
)

from .models import Thread
from .posting import SOURCE, price_text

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
                thread_id TEXT PRIMARY KEY,
                hearted INTEGER NOT NULL,
                last_check REAL,
                expired_since REAL,
                stopped INTEGER NOT NULL DEFAULT 0,
                notice_price TEXT,
                gone_told INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS md_links (
                target TEXT PRIMARY KEY,
                final TEXT NOT NULL
            );
            """
        )
        self._db.commit()
        self._migrate_hearted()
        self._add_notice_price()
        self._add_gone_told()
        self.posts = PostStore(self._db)
        self._next_prune_check = 0.0
        self.prune_if_due()  # at most once a day, however often the Store is opened

    def _migrate_hearted(self) -> None:
        """Hearted belongs to the Thread, not to one Watch's Post: a state file with one
        `md_hearted` row per (Watch, Thread) gets one row per Thread. Hearted if any row was,
        stopped if any was, re-checked when the earliest was due, Expired since the earliest.
        One transaction (another opener may be migrating: wait, then look again)."""
        def old_layout() -> bool:
            return any(r[1] == "watch_name" for r in self._db.execute("PRAGMA table_info(md_hearted)"))
        if not old_layout():
            return
        self._db.execute("BEGIN IMMEDIATE")
        try:
            if old_layout():
                self._db.execute("ALTER TABLE md_hearted RENAME TO md_hearted_legacy")
                self._db.execute(
                    "CREATE TABLE md_hearted (thread_id TEXT PRIMARY KEY, hearted INTEGER NOT NULL, "
                    "last_check REAL, expired_since REAL, stopped INTEGER NOT NULL DEFAULT 0)")
                self._db.execute(
                    "INSERT INTO md_hearted SELECT thread_id, MAX(hearted), "
                    "CASE WHEN COUNT(last_check) < COUNT(*) THEN NULL ELSE MIN(last_check) END, "
                    "MIN(expired_since), MAX(stopped) FROM md_hearted_legacy GROUP BY thread_id")
                self._db.execute("DROP TABLE md_hearted_legacy")
            self._db.commit()
        except BaseException:
            self._db.rollback()
            raise

    def _add_notice_price(self) -> None:
        """State files from before Change notices lack `md_hearted.notice_price`, the price the
        Post last showed (NULL: not recorded yet)."""
        if any(r[1] == "notice_price" for r in self._db.execute("PRAGMA table_info(md_hearted)")):
            return
        try:
            self._db.execute("ALTER TABLE md_hearted ADD COLUMN notice_price TEXT")
            self._db.commit()
        except sqlite3.OperationalError:  # another opener added it first
            self._db.rollback()

    def _add_gone_told(self) -> None:
        """State files from before the gone notice was remembered lack `md_hearted.gone_told`."""
        if any(r[1] == "gone_told" for r in self._db.execute("PRAGMA table_info(md_hearted)")):
            return
        try:
            self._db.execute(
                "ALTER TABLE md_hearted ADD COLUMN gone_told INTEGER NOT NULL DEFAULT 0")
            self._db.commit()
        except sqlite3.OperationalError:  # another opener added it first
            self._db.rollback()

    def gone_told(self, thread_id: str) -> bool:
        """The Change notice that the Thread is gone was sent (marking the Posts may still be to
        retry): it is not sent a second time."""
        return self._db.execute(
            "SELECT 1 FROM md_hearted WHERE thread_id = ? AND gone_told = 1", (thread_id,)
        ).fetchone() is not None

    def set_gone_told(self, thread_id: str) -> None:
        self._db.execute("UPDATE md_hearted SET gone_told = 1 WHERE thread_id = ?", (thread_id,))
        self._db.commit()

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

    def resolved_link(self, target: str) -> str | None:
        """Where the description link `target` finally led when it was resolved, or None."""
        row = self._db.execute("SELECT final FROM md_links WHERE target = ?", (target,)).fetchone()
        return None if row is None else str(row[0])

    def save_link(self, target: str, final: str) -> None:
        """Remember where `target` leads: it is never requested again (the final URL often has a
        per-request affiliate parameter, and a re-resolved link would look like a changed
        description)."""
        self._db.execute("INSERT OR REPLACE INTO md_links (target, final) VALUES (?, ?)",
                         (target, final))
        self._db.commit()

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

    def dismissed(self, watch_name: str, thread_id: str) -> bool:
        """A 💩 on the Watch's Post dismissed the Thread for it: it never posts it again."""
        return self.posts.is_dismissed(PostKey(SOURCE, watch_name, thread_id))

    def live_posts(self, thread_id: str) -> list[PostKey]:
        """The Posts of the Thread in the Message map, those a 💩 dismissed left out (they are
        deleted, not followed or edited)."""
        return [k for k in self.posts.posts_of_item(SOURCE, thread_id)
                if not self.posts.is_dismissed(k)]

    def handled(self, watch_name: str, thread_id: str) -> bool:
        """The Watch has made its final decision about this Thread: posted it, recorded it
        silently, or turned it down on its `match` rule. A Thread that failed a list-page rule
        (price, temperature, ...) is not handled: its data changes, so it is judged again each
        time it is seen. A dismissed Thread (💩 on its Post) counts as handled."""
        if self.dismissed(watch_name, thread_id):
            return True
        return self._db.execute(
            "SELECT 1 FROM md_thread_watch WHERE watch_name = ? AND thread_id = ? "
            "AND (matched = 1 OR notified = 1)",
            (watch_name, thread_id),
        ).fetchone() is not None

    def posted(self, watch_name: str, thread_id: str) -> bool:
        """The Watch has sent a Post for this Thread (or it was dismissed: nothing to send)."""
        if self.dismissed(watch_name, thread_id):
            return True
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
        """A reaction on one of a Post's messages. `hearted`: whether the Thread is Hearted now
        (a message of any Post of it carries a heart); the Watch of `key` does not matter. A
        Thread that is no longer re-checked (deleted, expired too long) stays that way."""
        self._db.execute(
            "INSERT INTO md_hearted (thread_id, hearted) VALUES (?, ?) "
            "ON CONFLICT (thread_id) DO UPDATE SET hearted = excluded.hearted, "
            "last_check = CASE WHEN excluded.hearted = 1 THEN NULL ELSE last_check END",
            (key.item_id, int(hearted)),
        )  # a heart makes the Thread due at once: its Hearted copy is sent or learns of the Watch
        if hearted:  # the price the Post shows, to compare the first re-check with
            row = self._db.execute(
                "SELECT json_extract(data, '$.price') FROM md_threads WHERE thread_id = ?",
                (key.item_id,)).fetchone()
            if row is not None:
                self._db.execute(
                    "UPDATE md_hearted SET notice_price = ? WHERE thread_id = ? "
                    "AND notice_price IS NULL", (price_text(row[0]), key.item_id))
        self._db.commit()

    def resync_hearts(self) -> None:
        """Make the Hearted Threads agree with the hearts in the Message map, at Thread level:
        a Thread is Hearted while a message of any of its Posts carries a heart. Hearts given
        while the Source was not running are only there. Without the Telegram tables there is
        nothing to read."""
        if not tables_exist(self._db, "messages"):
            return
        self._db.execute(  # a Hearted copy keeps the Thread followed, whatever the originals show
            "UPDATE md_hearted SET hearted = 0 WHERE hearted = 1 AND NOT EXISTS ("
            "SELECT 1 FROM messages m WHERE m.source = ? "
            "AND m.item_id = md_hearted.thread_id AND (m.hearted = 1 OR m.button_heart = 1)) AND NOT EXISTS ("
            f"SELECT 1 FROM messages c WHERE {copy_message_sql('c')} "
            "AND c.item_id = md_hearted.thread_id)", (SOURCE, SOURCE, COPY_WATCH_PREFIX))
        self._db.execute(
            "INSERT INTO md_hearted (thread_id, hearted) "
            "SELECT DISTINCT item_id, 1 FROM messages WHERE source = ? "
            "AND (hearted = 1 OR button_heart = 1) "
            "ON CONFLICT (thread_id) DO UPDATE SET hearted = 1",
            (SOURCE,),
        )
        self._db.commit()

    def due_rechecks(
        self, now: float, interval: float, limit: int
    ) -> list[tuple[str, float | None]]:
        """(thread id, expired since) of up to `limit` Hearted Threads whose last check is
        `interval` seconds ago or never, longest waiting first. A Hearted Thread is followed
        whatever happens to its Watches (paused, removed)."""
        rows = self._db.execute(
            "SELECT thread_id, expired_since FROM md_hearted "
            "WHERE hearted = 1 AND stopped = 0 AND (last_check IS NULL OR last_check <= ?) "
            "ORDER BY COALESCE(last_check, 0), thread_id LIMIT ?",
            (now - interval, limit),
        ).fetchall()
        return [(r[0], r[1]) for r in rows]

    def followed_threads(self) -> list[tuple[str, float | None]]:
        """(thread id, expired since) of every followed Hearted Thread, by id."""
        return [(r[0], r[1]) for r in self._db.execute(
            "SELECT thread_id, expired_since FROM md_hearted WHERE hearted = 1 AND stopped = 0 "
            "ORDER BY thread_id")]

    def overdue_rechecks(self, now: float, interval: float) -> int:
        """How many Hearted Threads were last checked more than twice `interval` ago."""
        return int(self._db.execute(
            "SELECT COUNT(*) FROM md_hearted WHERE hearted = 1 AND stopped = 0 "
            "AND last_check IS NOT NULL AND last_check <= ?",
            (now - 2 * interval,),
        ).fetchone()[0])

    def make_rechecks_due(self) -> None:
        """At service start every Hearted Thread is re-checked (in RECHECK_LIMIT-sized passes, as
        usual), however recently it was checked before. Clearing `last_check` also keeps the
        overdue warning (`overdue_rechecks` ignores NULL) from firing spuriously."""
        self._db.execute(
            "UPDATE md_hearted SET last_check = NULL WHERE hearted = 1 AND stopped = 0")
        self._db.commit()

    def long_expired(self, expired_before: float) -> list[tuple[str, float]]:
        """(thread id, expired since) of the followed Threads that have been Expired since
        `expired_before` or earlier: for mydealz they are gone."""
        rows = self._db.execute(
            "SELECT thread_id, expired_since FROM md_hearted WHERE hearted = 1 AND stopped = 0 "
            "AND expired_since IS NOT NULL AND expired_since <= ? ORDER BY thread_id",
            (expired_before,),
        ).fetchall()
        return [(r[0], r[1]) for r in rows]

    def notice_price(self, thread_id: str) -> str | None:
        """The price the Hearted Thread's Posts last showed (`price_text`; "" for none), None
        when it was not recorded. The baseline of a Change notice, kept across restarts."""
        row = self._db.execute(
            "SELECT notice_price FROM md_hearted WHERE thread_id = ?", (thread_id,)).fetchone()
        return row[0] if row else None

    def set_notice_price(self, thread_id: str, price: str) -> None:
        self._db.execute(
            "UPDATE md_hearted SET notice_price = ? WHERE thread_id = ?", (price, thread_id))
        self._db.commit()

    def stored_title(self, thread_id: str) -> str | None:
        """The Thread's title as last read, None if unknown."""
        row = self._db.execute(
            "SELECT json_extract(data, '$.title') FROM md_threads WHERE thread_id = ?",
            (thread_id,)).fetchone()
        return (row[0] or None) if row else None

    def mark_checked(self, thread_id: str, now: float) -> None:
        self._db.execute(
            "UPDATE md_hearted SET last_check = ? WHERE thread_id = ?", (now, thread_id))
        self._db.commit()

    def set_expired_since(self, thread_id: str, since: float | None) -> None:
        self._db.execute(
            "UPDATE md_hearted SET expired_since = ? WHERE thread_id = ?", (since, thread_id))
        self._db.commit()

    def stop_rechecking(self, thread_id: str) -> None:
        self._db.execute("UPDATE md_hearted SET stopped = 1 WHERE thread_id = ?", (thread_id,))
        self._db.commit()


_WATCH_TABLES = ("md_watches", "md_thread_watch", "md_quiet")


def _table_exists(db: sqlite3.Connection, table: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone() is not None


def followed_count(db: sqlite3.Connection, name: str | None = None) -> int:
    """How many Hearted Threads are followed: those the Watch `name` posted, or (`name` None)
    all of them. Reads a raw connection and tolerates a state file without the tables."""
    if not _table_exists(db, "md_hearted"):
        return 0
    if name is None:
        return int(db.execute(
            "SELECT COUNT(*) FROM md_hearted WHERE hearted = 1 AND stopped = 0").fetchone()[0])
    if not _table_exists(db, "md_thread_watch"):
        return 0
    return int(db.execute(
        "SELECT COUNT(*) FROM md_hearted h WHERE h.hearted = 1 AND h.stopped = 0 AND EXISTS "
        "(SELECT 1 FROM md_thread_watch w WHERE w.thread_id = h.thread_id AND w.watch_name = ? "
        "AND w.notified = 1)", (name,)).fetchone()[0])


def forget_mydealz_watch(
    db: sqlite3.Connection, name: str, *, keep_followed: bool = False
) -> None:
    """Delete everything stored for the Watch, Posts included (their Telegram messages stay).
    The Threads themselves are shared by all Watches and stay. `keep_followed`: the Hearted
    Threads the Watch posted stay followed (their Hearted flag and Message map stay, under the
    removed Watch's reserved name, see `tgpost.removed_watch`). Part of a larger transaction: does not commit."""
    hearted = _table_exists(db, "md_hearted")
    posted: list[str] = []
    if hearted and not keep_followed and _table_exists(db, "md_thread_watch"):
        posted = [r[0] for r in db.execute(
            "SELECT thread_id FROM md_thread_watch WHERE watch_name = ? AND notified = 1", (name,))]
    for table in _WATCH_TABLES:
        if _table_exists(db, table):
            db.execute(f"DELETE FROM {table} WHERE watch_name = ?", (name,))
    for thread_id in posted:  # Threads no Watch posted any more are not followed (those another
        db.execute(           # Watch posted, and those kept from a removed Watch, stay)
            "DELETE FROM md_hearted WHERE thread_id = ? AND NOT EXISTS (SELECT 1 FROM "
            "md_thread_watch w WHERE w.thread_id = md_hearted.thread_id AND w.notified = 1)",
            (thread_id,))
    forget_watch(db, SOURCE, name, keep_hearted=keep_followed)


def rename_mydealz_watch(db: sqlite3.Connection, old: str, new: str) -> None:
    """Move everything stored for the Watch to its new name. Does not commit."""
    for table in _WATCH_TABLES:
        if _table_exists(db, table):
            db.execute(f"UPDATE {table} SET watch_name = ? WHERE watch_name = ?", (new, old))
    rename_watch(db, SOURCE, old, new)
