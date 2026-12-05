"""SQLite state of the Telegram side: Message map, send progress, hearts, forwards.

`PostStore` works on a connection the caller owns (the same state file the Sources use) and
creates / migrates its own tables on construction.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from .housekeeping import limit_wal
from .post import PostKey, SendProgress, SentMessage

_ROLE_ORDER = "CASE role WHEN 'header' THEN 0 WHEN 'album' THEN 1 WHEN 'desc' THEN 2 ELSE 3 END"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    source TEXT NOT NULL,
    watch TEXT NOT NULL,
    item_id TEXT NOT NULL,
    album_sent INTEGER NOT NULL DEFAULT 0,
    chunks_sent INTEGER NOT NULL DEFAULT 0,
    post_ids TEXT,
    PRIMARY KEY (source, watch, item_id)
);
CREATE TABLE IF NOT EXISTS forwards (
    channel_id INTEGER NOT NULL,
    channel_msg_id INTEGER NOT NULL,
    discussion_id INTEGER NOT NULL,
    discussion_msg_id INTEGER NOT NULL,
    PRIMARY KEY (channel_id, channel_msg_id)
);
CREATE TABLE IF NOT EXISTS messages (
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    source TEXT NOT NULL,
    watch TEXT NOT NULL,
    item_id TEXT NOT NULL,
    role TEXT NOT NULL,
    pos INTEGER NOT NULL,
    photo_url TEXT,
    text TEXT,
    hearted INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, message_id)
);
CREATE TABLE IF NOT EXISTS heart_users (
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (chat_id, message_id, user_id)
);
CREATE INDEX IF NOT EXISTS messages_by_post ON messages (source, watch, item_id);
"""


class PostStore:
    def __init__(self, db: sqlite3.Connection, *, legacy_source: str | None = None) -> None:
        """`legacy_source` names the Source whose Posts a state file from before Posts had a
        source belongs to (its Message map has no `source` column yet). Such a file is migrated
        in place, once; without `legacy_source` it is refused."""
        self._db = db
        limit_wal(db)
        columns = self._columns("messages")
        if columns and "source" not in columns:
            if legacy_source is None:
                raise ValueError("the state file has a Message map without sources; "
                                 "pass legacy_source to migrate it")
            self._migrate_legacy_messages(legacy_source)
        self._db.executescript(_SCHEMA)
        self._db.commit()

    def _columns(self, table: str) -> set[str]:
        return {row[1] for row in self._db.execute(f"PRAGMA table_info({table})")}

    def _migrate_legacy_messages(self, source: str) -> None:
        """messages (search_name, ad_id) -> messages (source, watch, item_id), atomically."""
        self._db.commit()  # DDL is only transactional inside an explicit BEGIN
        self._db.execute("BEGIN")
        try:
            self._db.execute("DROP INDEX IF EXISTS messages_by_listing")
            self._db.execute("ALTER TABLE messages RENAME TO messages_legacy")
            self._db.execute(
                "CREATE TABLE messages (chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, "
                "source TEXT NOT NULL, watch TEXT NOT NULL, item_id TEXT NOT NULL, "
                "role TEXT NOT NULL, pos INTEGER NOT NULL, photo_url TEXT, text TEXT, "
                "hearted INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (chat_id, message_id))"
            )
            self._db.execute(
                "INSERT INTO messages SELECT chat_id, message_id, ?, search_name, ad_id, role, "
                "pos, photo_url, text, hearted FROM messages_legacy",
                (source,),
            )
            self._db.execute("DROP TABLE messages_legacy")
        except BaseException:
            self._db.rollback()
            raise
        self._db.commit()

    # ---- send progress -------------------------------------------------------------------
    def progress(self, key: PostKey) -> SendProgress:
        """What of the Post was confirmed so far (nothing for an unknown Post)."""
        row = self._db.execute(
            "SELECT album_sent, chunks_sent, post_ids FROM posts "
            "WHERE source = ? AND watch = ? AND item_id = ?",
            (key.source, key.watch, key.item_id),
        ).fetchone()
        if row is None:
            return SendProgress()
        post_ids = tuple(int(x) for x in row[2].split(",")) if row[2] else ()
        return SendProgress(bool(row[0]), row[1], post_ids)

    def save_progress(self, key: PostKey, progress: SendProgress) -> None:
        """Record the progress and the messages confirmed so far, in one transaction."""
        self.set_progress(key, progress.album_sent, progress.chunks_sent, progress.post_ids,
                          commit=False)
        self._add_messages(key, progress.sent)
        self._db.commit()

    def set_progress(
        self, key: PostKey, album_sent: bool, chunks_sent: int, post_ids: tuple[int, ...],
        *, commit: bool = True,
    ) -> None:
        self._db.execute(
            "INSERT INTO posts (source, watch, item_id, album_sent, chunks_sent, post_ids) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (source, watch, item_id) DO UPDATE SET "
            "album_sent = excluded.album_sent, chunks_sent = excluded.chunks_sent, "
            "post_ids = excluded.post_ids",
            (key.source, key.watch, key.item_id, int(album_sent), chunks_sent,
             ",".join(map(str, post_ids)) if post_ids else None),
        )
        if commit:
            self._db.commit()

    def clear_progress(self, key: PostKey, *, commit: bool = True) -> None:
        """The Post was deleted: forget what was sent."""
        self._db.execute(
            "DELETE FROM posts WHERE source = ? AND watch = ? AND item_id = ?",
            (key.source, key.watch, key.item_id),
        )
        if commit:
            self._db.commit()

    # ---- message map ---------------------------------------------------------------------
    def _add_messages(self, key: PostKey, messages: Iterable[SentMessage]) -> None:
        for m in messages:
            self._db.execute(
                "INSERT INTO messages (chat_id, message_id, source, watch, item_id, role, pos, "
                "photo_url, text) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (chat_id, message_id) DO UPDATE SET source = excluded.source, "
                "watch = excluded.watch, item_id = excluded.item_id, role = excluded.role, "
                "pos = excluded.pos, photo_url = excluded.photo_url, text = excluded.text",
                (m.chat_id, m.message_id, key.source, key.watch, key.item_id, m.role, m.pos,
                 m.photo_url, m.text),
            )

    def add_messages(self, key: PostKey, messages: Iterable[SentMessage]) -> None:
        self._add_messages(key, messages)
        self._db.commit()

    def messages(self, key: PostKey) -> list[SentMessage]:
        rows = self._db.execute(
            "SELECT chat_id, message_id, role, pos, photo_url, text FROM messages "
            f"WHERE source = ? AND watch = ? AND item_id = ? ORDER BY {_ROLE_ORDER}, pos",
            (key.source, key.watch, key.item_id),
        ).fetchall()
        return [SentMessage(*row) for row in rows]

    def update_message(
        self, chat_id: int, message_id: int, *, photo_url: str | None = None, text: str | None = None
    ) -> None:
        """Record what an edit changed; arguments left as None keep their stored value."""
        self._db.execute(
            "UPDATE messages SET photo_url = COALESCE(?, photo_url), text = COALESCE(?, text) "
            "WHERE chat_id = ? AND message_id = ?",
            (photo_url, text, chat_id, message_id),
        )
        self._db.commit()

    def delete_message(self, chat_id: int, message_id: int) -> None:
        self._db.execute(
            "DELETE FROM heart_users WHERE chat_id = ? AND message_id = ?", (chat_id, message_id)
        )
        self._db.execute(
            "DELETE FROM messages WHERE chat_id = ? AND message_id = ?", (chat_id, message_id)
        )
        self._db.commit()

    def delete_messages(self, key: PostKey) -> None:
        self._db.execute(
            "DELETE FROM heart_users WHERE (chat_id, message_id) IN "
            "(SELECT chat_id, message_id FROM messages "
            "WHERE source = ? AND watch = ? AND item_id = ?)",
            (key.source, key.watch, key.item_id),
        )
        self._db.execute(
            "DELETE FROM messages WHERE source = ? AND watch = ? AND item_id = ?",
            (key.source, key.watch, key.item_id),
        )
        self._db.commit()

    # ---- hearts --------------------------------------------------------------------------
    def set_hearted(self, chat_id: int, message_id: int, hearted: bool) -> tuple[PostKey, bool] | None:
        """Record a heart (or its removal) on a mapped message. Returns the Post it belongs to
        and whether the Post is hearted now (any of its messages is), or None for an unmapped
        message."""
        row = self._db.execute(
            "SELECT source, watch, item_id FROM messages WHERE chat_id = ? AND message_id = ?",
            (chat_id, message_id),
        ).fetchone()
        if row is None:
            return None
        key = PostKey(*row)
        self._db.execute(
            "UPDATE messages SET hearted = ? WHERE chat_id = ? AND message_id = ?",
            (int(hearted), chat_id, message_id),
        )
        self._db.commit()
        return key, self.is_hearted(key)

    def set_user_heart(
        self, chat_id: int, message_id: int, user_id: int, hearted: bool
    ) -> tuple[PostKey, bool] | None:
        """One user (or anonymous actor chat) hearts / un-hearts a message in a group or private
        chat. The message counts as hearted while at least one user's heart is recorded."""
        if hearted:
            self._db.execute(
                "INSERT OR IGNORE INTO heart_users (chat_id, message_id, user_id) VALUES (?, ?, ?)",
                (chat_id, message_id, user_id),
            )
        else:
            self._db.execute(
                "DELETE FROM heart_users WHERE chat_id = ? AND message_id = ? AND user_id = ?",
                (chat_id, message_id, user_id),
            )
        any_left = self._db.execute(
            "SELECT 1 FROM heart_users WHERE chat_id = ? AND message_id = ?", (chat_id, message_id)
        ).fetchone() is not None
        return self.set_hearted(chat_id, message_id, any_left)

    def is_hearted(self, key: PostKey) -> bool:
        """True while at least one message of the Post carries a heart."""
        return self._db.execute(
            "SELECT 1 FROM messages WHERE source = ? AND watch = ? AND item_id = ? AND hearted = 1",
            (key.source, key.watch, key.item_id),
        ).fetchone() is not None

    # ---- forwards ------------------------------------------------------------------------
    def save_forward(
        self, channel_id: int, channel_msg_id: int, discussion_id: int, discussion_msg_id: int
    ) -> None:
        """Remember that channel post `channel_msg_id` was auto-forwarded to the discussion group."""
        self._db.execute(
            "INSERT OR REPLACE INTO forwards VALUES (?, ?, ?, ?)",
            (channel_id, channel_msg_id, discussion_id, discussion_msg_id),
        )
        self._db.commit()

    def get_forward(self, channel_id: int, channel_msg_id: int) -> tuple[int, int] | None:
        """(discussion chat id, message id of the forward) for a channel post, if seen."""
        row = self._db.execute(
            "SELECT discussion_id, discussion_msg_id FROM forwards "
            "WHERE channel_id = ? AND channel_msg_id = ?",
            (channel_id, channel_msg_id),
        ).fetchone()
        return None if row is None else (row[0], row[1])

    def delete_forward(self, channel_id: int, channel_msg_id: int) -> None:
        self._db.execute(
            "DELETE FROM forwards WHERE channel_id = ? AND channel_msg_id = ?",
            (channel_id, channel_msg_id),
        )
        self._db.commit()


# ---- whole-Watch changes, for the Orchestrator: part of a larger transaction (no commit) ------
def _table_exists(db: sqlite3.Connection, table: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone() is not None


def forget_watch(db: sqlite3.Connection, source: str, watch: str) -> None:
    """Delete the send progress, Message map rows, hearts and forward records of every Post of
    the Watch. The Telegram messages themselves are not touched. Does not commit."""
    if not _table_exists(db, "messages"):
        return
    mine = "(SELECT chat_id, message_id FROM messages WHERE source = ? AND watch = ?)"
    db.execute(f"DELETE FROM heart_users WHERE (chat_id, message_id) IN {mine}", (source, watch))
    db.execute(f"DELETE FROM forwards WHERE (channel_id, channel_msg_id) IN {mine}",
               (source, watch))
    db.execute("DELETE FROM messages WHERE source = ? AND watch = ?", (source, watch))
    db.execute("DELETE FROM posts WHERE source = ? AND watch = ?", (source, watch))


def rename_watch(db: sqlite3.Connection, source: str, old: str, new: str) -> None:
    """Move every Post of the Watch to its new name (`posts` and `messages`; hearts and forward
    records hang on message ids and need no change). Does not commit."""
    if not _table_exists(db, "messages"):
        return
    for table in ("messages", "posts"):
        db.execute(f"UPDATE {table} SET watch = ? WHERE source = ? AND watch = ?",
                   (new, source, old))
