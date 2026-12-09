"""SQLite state of the Telegram side: Message map, send progress, hearts, forwards.

`PostStore` works on a connection the caller owns (the same state file the Sources use) and
creates / migrates its own tables on construction.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from .housekeeping import limit_wal
from .post import PostKey, SendProgress, SentMessage, shown_match_reason

_ROLE_ORDER = "CASE role WHEN 'header' THEN 0 WHEN 'album' THEN 1 WHEN 'desc' THEN 2 WHEN 'extra' THEN 3 ELSE 4 END"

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
    heart_stale INTEGER NOT NULL DEFAULT 0,
    poo_seen INTEGER,
    button_heart INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, message_id)
);
CREATE TABLE IF NOT EXISTS heart_users (
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (chat_id, message_id, user_id)
);
CREATE TABLE IF NOT EXISTS hearted_copies (
    source TEXT NOT NULL,
    item_id TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    watches TEXT NOT NULL,
    marked TEXT NOT NULL DEFAULT '[]',
    done INTEGER NOT NULL DEFAULT 0,
    stopped INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (source, item_id, chat_id)
);
CREATE TABLE IF NOT EXISTS dismissed (
    source TEXT NOT NULL,
    watch TEXT NOT NULL,
    item_id TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (source, watch, item_id)
);
CREATE INDEX IF NOT EXISTS messages_by_post ON messages (source, watch, item_id);
CREATE INDEX IF NOT EXISTS messages_by_item ON messages (source, item_id);
"""


# The Watch name under which the Message map keeps a Hearted copy: it starts with a control
# character, so it is never the name of a Watch (a Watch's name is text typed by the user).
COPY_WATCH_PREFIX = "\x1fhearted:"


def is_copy_watch(watch: str) -> bool:
    return watch.startswith(COPY_WATCH_PREFIX)


# The Watch name under which the Message map keeps the Posts of a Hearted item whose Watch was
# removed: `REMOVED_WATCH_PREFIX + name`. It starts with a control character, so no Watch (a
# name typed by the user) can ever have it: a new Watch of the same name starts afresh, and a
# rename onto the name of a removed Watch deletes nothing of it.
REMOVED_WATCH_PREFIX = "\x1fremoved:"


def removed_watch(watch: str) -> str:
    """The reserved name a removed Watch's kept Posts and records are filed under."""
    return REMOVED_WATCH_PREFIX + watch


def is_removed_watch(watch: str) -> bool:
    return watch.startswith(REMOVED_WATCH_PREFIX)


def display_watch(watch: str) -> str:
    """The Watch name as a person reads it: a reserved name of a removed Watch shows the name
    the Watch had."""
    return watch[len(REMOVED_WATCH_PREFIX):] if is_removed_watch(watch) else watch


def copy_message_sql(alias: str) -> str:
    """SQL condition (parameters: the Source name, `COPY_WATCH_PREFIX`) that `alias` is a row of
    the `messages` table that belongs to a Hearted copy of the item of the row to compare with:
    use as `EXISTS (SELECT 1 FROM messages c WHERE <this>  AND c.item_id = ...)`."""
    return f"{alias}.source = ? AND substr({alias}.watch, 1, {len(COPY_WATCH_PREFIX)}) = ?"


def copy_key(source: str, item_id: str, chat_id: int) -> PostKey:
    """The key of the Hearted copy of an item in the Hearted chat `chat_id`: a Post of its own
    (own send progress, own Message map rows), one per (Source, item, chat)."""
    return PostKey(source, f"{COPY_WATCH_PREFIX}{chat_id}", item_id)


@dataclass(frozen=True)
class CopyRecord:
    """What is remembered of one Hearted copy: the Watches it names, the Watches whose original
    Post got the `❤ → Merkliste` marker, and whether the copy was sent in full (until then the
    intent stands and a restart resumes the send). `stopped`: following was stopped (a 💩 on
    the copy, the ❤ removed from the original): the copy is to be deleted and the record never
    resumed."""

    watches: tuple[str, ...]
    marked: tuple[str, ...]
    done: bool
    stopped: bool = False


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
        if "stopped" not in self._columns("hearted_copies"):  # from before copies could be stopped
            self._db.execute(
                "ALTER TABLE hearted_copies ADD COLUMN stopped INTEGER NOT NULL DEFAULT 0")
        if "heart_stale" not in self._columns("messages"):  # from before a 💩 stop was remembered
            self._db.execute(
                "ALTER TABLE messages ADD COLUMN heart_stale INTEGER NOT NULL DEFAULT 0")
        if "poo_seen" not in self._columns("messages"):  # NULL: a total nobody saw yet
            self._db.execute("ALTER TABLE messages ADD COLUMN poo_seen INTEGER")
        if "button_heart" not in self._columns("messages"):  # from before the ❤ button
            self._db.execute(
                "ALTER TABLE messages ADD COLUMN button_heart INTEGER NOT NULL DEFAULT 0")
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
                "photo_url, text, poo_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0) "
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

    def is_posted(self, key: PostKey) -> bool:
        """The Post has a content message in the Message map (album, header, desc or extra). Its
        button message alone does not make it posted."""
        return self._db.execute(
            "SELECT 1 FROM messages WHERE source = ? AND watch = ? AND item_id = ? "
            "AND role != 'buttons' LIMIT 1", (key.source, key.watch, key.item_id)
        ).fetchone() is not None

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
    def set_hearted(
        self, chat_id: int, message_id: int, hearted: bool, *, from_count: bool = False
    ) -> tuple[PostKey, bool] | None:
        """Record a heart (or its removal) on a mapped message. Returns the Post it belongs to
        and whether its item is Hearted now (a message of any Post of the item carries a heart:
        Hearted belongs to the item within its Source, not to one Post), or None for an unmapped
        message. A heart on a message of a Hearted copy is not recorded and reports nothing: only
        the originals carry hearts, and a 💩 on the copy is `stop_copy`. Taking the last heart
        off an original stops the Hearted copies of the item (`stopped`).

        `from_count` says the news is a reaction total (channels), which cannot tell a new heart
        from another reaction: after a 💩 stop the message is `heart_stale`, and a total above 0
        is ignored until it has been 0 once."""
        row = self._db.execute(
            "SELECT source, watch, item_id, hearted, heart_stale FROM messages "
            "WHERE chat_id = ? AND message_id = ?", (chat_id, message_id),
        ).fetchone()
        if row is None or is_copy_watch(row[1]):
            return None
        if self.is_dismissed(PostKey(row[0], row[1], row[2])):
            return None  # a dismissed Post is deleted soon: hearts on it do not count
        if hearted and from_count and row[4]:
            return None
        key = PostKey(row[0], row[1], row[2])
        self._db.execute(
            "UPDATE messages SET hearted = ?, heart_stale = 0 "
            "WHERE chat_id = ? AND message_id = ?",
            (int(hearted), chat_id, message_id),
        )
        item_hearted = self.is_item_hearted(key.source, key.item_id)
        if not item_hearted and row[3]:  # the last heart went: stop following the item's copies
            self._db.execute(
                "UPDATE hearted_copies SET stopped = 1 WHERE source = ? AND item_id = ?",
                (key.source, key.item_id))
        elif not item_hearted and not row[3] and self._has_live_copy(key.source, key.item_id):
            # nothing changed on this message (e.g. another reaction on it) and the heart is
            # held by the copy, not by an original: not a heart event
            self._db.commit()
            return None
        self._db.commit()
        return key, item_hearted

    def _has_live_copy(self, source: str, item_id: str) -> bool:
        return self._db.execute(
            "SELECT 1 FROM hearted_copies WHERE source = ? AND item_id = ? AND stopped = 0",
            (source, item_id)).fetchone() is not None

    def stop_copy(
        self, chat_id: int, message_id: int, *, current_chat: int | None = None
    ) -> tuple[PostKey, bool] | None:
        """A 💩 on a message of a Hearted copy: following the item stops. The copy is marked
        `stopped` (to be deleted) and every heart of the item is taken off, so the item is not
        Hearted any more. Returns the copy's key and False (the item's Hearted state, as
        `set_hearted` does), or None when the message does not belong to a Hearted copy, or (with
        `current_chat` given) to a copy in a former Hearted chat: those are left alone."""
        row = self._db.execute(
            "SELECT source, watch, item_id FROM messages WHERE chat_id = ? AND message_id = ?",
            (chat_id, message_id)).fetchone()
        if row is None or not is_copy_watch(row[1]):
            return None
        source, watch, item_id = row
        copy_chat = int(watch[len(COPY_WATCH_PREFIX):])
        if current_chat is not None and copy_chat != current_chat:
            return None
        self._db.execute(
            "DELETE FROM heart_users WHERE (chat_id, message_id) IN "
            "(SELECT chat_id, message_id FROM messages WHERE source = ? AND item_id = ?)",
            (source, item_id))
        self._db.execute(
            "UPDATE messages SET heart_stale = CASE WHEN hearted = 1 THEN 1 ELSE heart_stale END, "
            "hearted = 0, button_heart = 0 WHERE source = ? AND item_id = ?", (source, item_id))
        self._db.execute(
            "UPDATE hearted_copies SET stopped = 1 WHERE source = ? AND item_id = ? AND chat_id = ?",
            (source, item_id, copy_chat))
        self._db.commit()
        return PostKey(source, watch, item_id), False

    def record_poo(self, chat_id: int, message_id: int, total: int) -> None:
        """Remember the 💩 total a channel reports for a mapped message (`messages.poo_seen`)."""
        self._db.execute(
            "UPDATE messages SET poo_seen = ? WHERE chat_id = ? AND message_id = ?",
            (total, chat_id, message_id))
        self._db.commit()

    def dismiss_poo_seen(self) -> list[tuple[PostKey, tuple[PostKey, bool] | None]]:
        """Repair for Posts a 💩 was recorded on (`poo_seen` above 0) but that were never
        dismissed (an older rule only dismissed on a rising total): dismiss them. Each result is
        the Post's key and what `dismiss_post` reported about its hearts."""
        rows = self._db.execute(
            "SELECT chat_id, message_id FROM messages WHERE poo_seen > 0 "
            "ORDER BY chat_id, message_id").fetchall()
        done: list[tuple[PostKey, tuple[PostKey, bool] | None]] = []
        for chat_id, message_id in rows:
            key = self._post_row(chat_id, message_id)
            if key is None or self.is_dismissed(key):
                continue
            done.append((key, self.dismiss_post(chat_id, message_id)))
        return done

    def set_user_heart(
        self, chat_id: int, message_id: int, user_id: int, hearted: bool
    ) -> tuple[PostKey, bool] | None:
        """One user (or anonymous actor chat) hearts / un-hearts a message in a group or private
        chat. The message counts as hearted while at least one user's heart is recorded. The
        result is as for `set_hearted`: whether the item is Hearted now."""
        if self._is_copy_message(chat_id, message_id):
            return None  # hearts are not kept on a Hearted copy
        post = self._post_row(chat_id, message_id)
        if post is not None and self.is_dismissed(post):
            return None  # a dismissed Post is deleted soon: hearts on it do not count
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

    def set_button_heart(self, chat_id: int, message_id: int) -> tuple[PostKey, bool] | None:
        """The ❤ button of a Post's button message was pressed: the item is Hearted. The heart is
        kept on the button row apart from reactions (`button_heart`), so a reaction total or a
        user removing their own ❤ on that message does not take it off; only `clear_hearts` (the
        button again) and a 💩 do. Returns the Post's key and True, None for a message that is
        not the button message of a Post, or of a dismissed Post."""
        key = self.button_post(chat_id, message_id)
        if key is None or self.is_dismissed(key):
            return None
        self._db.execute(
            "UPDATE messages SET button_heart = 1 WHERE chat_id = ? AND message_id = ?",
            (chat_id, message_id))
        self._db.commit()
        return key, True

    def _is_copy_message(self, chat_id: int, message_id: int) -> bool:
        row = self._db.execute(
            "SELECT watch FROM messages WHERE chat_id = ? AND message_id = ?",
            (chat_id, message_id)).fetchone()
        return row is not None and is_copy_watch(row[0])

    def chat_of(self, key: PostKey) -> int | None:
        """The chat the Post was sent to (that of its first album or header message), None
        when no message of it is mapped."""
        row = self._db.execute(
            "SELECT chat_id FROM messages WHERE source = ? AND watch = ? AND item_id = ? "
            f"AND role IN ('album', 'header') ORDER BY {_ROLE_ORDER}, pos LIMIT 1",
            (key.source, key.watch, key.item_id)).fetchone()
        return int(row[0]) if row else None

    def is_hearted(self, key: PostKey) -> bool:
        """True while at least one message of this Post carries a heart (a reaction, or the ❤
        button) (see `is_item_hearted` for whether the item is Hearted)."""
        return self._db.execute(
            "SELECT 1 FROM messages WHERE source = ? AND watch = ? AND item_id = ? "
            "AND (hearted = 1 OR button_heart = 1)",
            (key.source, key.watch, key.item_id),
        ).fetchone() is not None

    def is_item_hearted(self, source: str, item_id: str) -> bool:
        """True while at least one message of any Post of the item carries a heart: the item is
        Hearted."""
        return self._db.execute(
            "SELECT 1 FROM messages WHERE source = ? AND item_id = ? "
            "AND (hearted = 1 OR button_heart = 1)",
            (source, item_id),
        ).fetchone() is not None

    def posts_of_item(self, source: str, item_id: str) -> list[PostKey]:
        """Every Post of the item that has messages in the Message map, one per Watch, by Watch
        name."""
        rows = self._db.execute(
            "SELECT DISTINCT watch FROM messages WHERE source = ? AND item_id = ? ORDER BY watch",
            (source, item_id),
        ).fetchall()
        return [PostKey(source, row[0], item_id) for row in rows if not is_copy_watch(row[0])]

    def first_message(self, key: PostKey) -> SentMessage | None:
        """The message that starts the Post (its first album photo or its header): the channel
        post in Comments mode. None when no message of it is mapped."""
        return next((m for m in self.messages(key) if m.role in ("album", "header")), None)

    def match_reason(self, key: PostKey) -> str:
        """The Match reason the Post's first message shows now ("" when none, or the Post is
        not mapped): for a Source that cannot compute it any more (the Watch is paused or
        removed) and keeps what was shown."""
        first = self.first_message(key)
        if first is None:
            return ""
        return shown_match_reason(first.text or "")

    # ---- dismissed items (💩 on a Post) ----------------------------------------------------
    def dismiss_post(self, chat_id: int, message_id: int) -> tuple[PostKey, bool] | None:
        """A 💩 on a message of a Watch's Post (its channel post, a photo, the automatic forward
        in the discussion group or a description comment): the item is dismissed for that Watch.
        The intent is recorded (`pending_dismissals`: the Post is deleted later, by the Source's
        own thread) and the hearts of the Post are taken off; when that leaves the item un-hearted
        its Hearted copies are stopped. Returns the Post's key and whether the item is Hearted
        now when a heart went (the news for `on_hearted`), else None. Also None for a message
        that is not in the Message map, one of a Hearted copy (that is `stop_copy`), and a Post
        that is dismissed already."""
        key = self._post_row(chat_id, message_id)
        if key is None or self.is_dismissed(key):
            return None
        self._db.execute(
            "INSERT INTO dismissed (source, watch, item_id) VALUES (?, ?, ?)",
            (key.source, key.watch, key.item_id))
        mine = ("(SELECT chat_id, message_id FROM messages "
                "WHERE source = ? AND watch = ? AND item_id = ?)")
        args = (key.source, key.watch, key.item_id)
        was_hearted = self.is_hearted(key)
        self._db.execute(f"DELETE FROM heart_users WHERE (chat_id, message_id) IN {mine}", args)
        self._db.execute(
            "UPDATE messages SET hearted = 0, button_heart = 0 "
            "WHERE source = ? AND watch = ? AND item_id = ?", args)
        item_hearted = self.is_item_hearted(key.source, key.item_id)
        if was_hearted and not item_hearted:  # the last heart went: stop following its copies
            self._db.execute(
                "UPDATE hearted_copies SET stopped = 1 WHERE source = ? AND item_id = ?",
                (key.source, key.item_id))
        self._db.commit()
        return (key, item_hearted) if was_hearted else None

    def button_post(self, chat_id: int, message_id: int) -> PostKey | None:
        """The key of the Watch's Post when the message is its button message (role "buttons"),
        else None."""
        row = self._db.execute(
            "SELECT source, watch, item_id FROM messages "
            "WHERE chat_id = ? AND message_id = ? AND role = 'buttons'",
            (chat_id, message_id)).fetchone()
        if row is None or is_copy_watch(row[1]):
            return None
        return PostKey(row[0], row[1], row[2])

    def clear_hearts(self, key: PostKey) -> tuple[PostKey, bool] | None:
        """Take every heart off the item of the Post (all messages of all its Posts, users' hearts
        too), as the ❤ button does when it un-hearts. A message that carried a heart is
        `heart_stale`, so a reaction total still showing in a channel does not heart it again
        until it has been 0. Returns (key, False) when a heart went (the news for `on_hearted`;
        the item's Hearted copies stop), else None."""
        was_hearted = self.is_item_hearted(key.source, key.item_id)
        self._db.execute(
            "DELETE FROM heart_users WHERE (chat_id, message_id) IN "
            "(SELECT chat_id, message_id FROM messages WHERE source = ? AND item_id = ?)",
            (key.source, key.item_id))
        self._db.execute(
            "UPDATE messages SET heart_stale = CASE WHEN hearted = 1 THEN 1 ELSE heart_stale END, "
            "hearted = 0, button_heart = 0 WHERE source = ? AND item_id = ?",
            (key.source, key.item_id))
        if was_hearted:
            self._db.execute(
                "UPDATE hearted_copies SET stopped = 1 WHERE source = ? AND item_id = ?",
                (key.source, key.item_id))
        self._db.commit()
        return (key, False) if was_hearted else None

    def has_post_message(self, chat_id: int, message_id: int) -> bool:
        """The message belongs to a Watch's Post (not a Hearted copy): mapped, or the automatic
        forward of a mapped channel post."""
        return self._post_row(chat_id, message_id) is not None

    def post_key(self, chat_id: int, message_id: int) -> PostKey | None:
        """The key of the Watch's Post the message belongs to, None when it is none."""
        return self._post_row(chat_id, message_id)

    def _post_row(self, chat_id: int, message_id: int) -> PostKey | None:
        row = self._db.execute(
            "SELECT source, watch, item_id FROM messages WHERE chat_id = ? AND message_id = ?",
            (chat_id, message_id)).fetchone()
        if row is None:  # the forward in the discussion group is not a mapped message
            row = self._db.execute(
                "SELECT m.source, m.watch, m.item_id FROM forwards f JOIN messages m "
                "ON m.chat_id = f.channel_id AND m.message_id = f.channel_msg_id "
                "WHERE f.discussion_id = ? AND f.discussion_msg_id = ?",
                (chat_id, message_id)).fetchone()
        if row is None or is_copy_watch(row[1]):
            return None
        return PostKey(row[0], row[1], row[2])

    def is_dismissed(self, key: PostKey) -> bool:
        """The item was dismissed (💩) for the Watch: it never posts it again."""
        return self._db.execute(
            "SELECT 1 FROM dismissed WHERE source = ? AND watch = ? AND item_id = ?",
            (key.source, key.watch, key.item_id)).fetchone() is not None

    def pending_dismissals(self, source: str) -> list[PostKey]:
        """The Posts of the Source dismissed but not deleted yet, by Watch and item id."""
        rows = self._db.execute(
            "SELECT watch, item_id FROM dismissed WHERE source = ? AND done = 0 "
            "ORDER BY watch, item_id", (source,)).fetchall()
        return [PostKey(source, r[0], r[1]) for r in rows]

    def finish_dismissal(
        self, key: PostKey, *, was_hearted: bool = False
    ) -> tuple[PostKey, bool] | None:
        """The dismissed Post was deleted: forget its messages and send progress; the item stays
        dismissed. `was_hearted`: the item was Hearted before the deletion began (its messages
        go one by one, so only the caller can tell). When that leaves a heart-less item (a heart
        that reached the Post after it was dismissed, in a state file from before those were
        ignored), its Hearted copies stop and the result is (key, False), as for `dismiss_post`; else None."""
        self.delete_messages(key)
        stopped = was_hearted and not self.is_item_hearted(key.source, key.item_id)
        if stopped:
            self._db.execute(
                "UPDATE hearted_copies SET stopped = 1 WHERE source = ? AND item_id = ?",
                (key.source, key.item_id))
        self.clear_progress(key, commit=False)
        self._db.execute(
            "UPDATE dismissed SET done = 1 WHERE source = ? AND watch = ? AND item_id = ?",
            (key.source, key.watch, key.item_id))
        self._db.commit()
        return (key, False) if stopped else None

    # ---- Hearted copies ------------------------------------------------------------------
    def copy(self, source: str, item_id: str, chat_id: int) -> CopyRecord | None:
        row = self._db.execute(
            "SELECT watches, marked, done, stopped FROM hearted_copies "
            "WHERE source = ? AND item_id = ? AND chat_id = ?", (source, item_id, chat_id),
        ).fetchone()
        if row is None:
            return None
        return CopyRecord(
            tuple(json.loads(row[0])), tuple(json.loads(row[1])), bool(row[2]), bool(row[3]))

    def begin_copy(self, source: str, item_id: str, chat_id: int, watches: Iterable[str]) -> None:
        """Record the intent to copy the item into `chat_id`, before anything is sent. A
        record that exists stays (the copy is not started again)."""
        self._db.execute(
            "INSERT OR IGNORE INTO hearted_copies (source, item_id, chat_id, watches) "
            "VALUES (?, ?, ?, ?)", (source, item_id, chat_id, json.dumps(list(watches))))
        self._db.commit()

    def update_copy(
        self, source: str, item_id: str, chat_id: int, *, watches: Iterable[str] | None = None,
        marked: Iterable[str] | None = None, done: bool | None = None,
    ) -> None:
        """Change what is remembered of a copy; arguments left as None stay."""
        self._db.execute(
            "UPDATE hearted_copies SET watches = COALESCE(?, watches), "
            "marked = COALESCE(?, marked), done = COALESCE(?, done) "
            "WHERE source = ? AND item_id = ? AND chat_id = ?",
            (None if watches is None else json.dumps(list(watches)),
             None if marked is None else json.dumps(list(marked)),
             None if done is None else int(done), source, item_id, chat_id))
        self._db.commit()

    def drop_copy(self, source: str, item_id: str, chat_id: int) -> None:
        """Forget the copy for good: its record, its send progress and its Message map rows (the
        Telegram messages are not touched). A later copy of the item starts afresh."""
        key = copy_key(source, item_id, chat_id)
        self.delete_messages(key)
        self.clear_progress(key, commit=False)
        self._db.execute(
            "DELETE FROM hearted_copies WHERE source = ? AND item_id = ? AND chat_id = ?",
            (source, item_id, chat_id))
        self._db.commit()

    def stopped_copies(self, source: str, chat_id: int) -> list[str]:
        """The items whose copy in `chat_id` was stopped and is not deleted yet, by item id."""
        rows = self._db.execute(
            "SELECT item_id FROM hearted_copies WHERE source = ? AND chat_id = ? AND stopped = 1 "
            "ORDER BY item_id", (source, chat_id)).fetchall()
        return [r[0] for r in rows]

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


def forget_watch(
    db: sqlite3.Connection, source: str, watch: str, *, keep_hearted: bool = False,
) -> None:
    """Delete the send progress, Message map rows, hearts and forward records of every Post of
    the Watch. The Telegram messages themselves are not touched. Does not commit.

    `keep_hearted`: the Posts of Hearted items are not deleted but filed under the reserved
    name `removed_watch(watch)` (their Message map, hearts and forwards stay as they are),
    because a Hearted item is followed whatever happens to its Watch. No Watch can have that
    name, so a new Watch of the same name does not meet them."""
    if not _table_exists(db, "messages"):
        return
    if _table_exists(db, "dismissed"):  # a new Watch of the same name dismissed nothing
        db.execute("DELETE FROM dismissed WHERE source = ? AND watch = ? AND done = 1",
                   (source, watch))
        # a Post dismissed but not deleted yet is still deleted by its Source: it moves, with
        # its messages, under the reserved name
        reserved = removed_watch(watch)
        for (item_id,) in db.execute(
                "SELECT item_id FROM dismissed WHERE source = ? AND watch = ?",
                (source, watch)).fetchall():
            db.execute("DELETE FROM dismissed WHERE source = ? AND watch = ? AND item_id = ?",
                       (source, reserved, item_id))
            db.execute("UPDATE dismissed SET watch = ? WHERE source = ? AND watch = ? "
                       "AND item_id = ?", (reserved, source, watch, item_id))
            _move_post(db, source, watch, reserved, item_id)
    if keep_hearted:
        reserved = removed_watch(watch)
        kept = ("SELECT DISTINCT m.item_id FROM messages m WHERE m.source = ? AND m.watch = ? "
                "AND (EXISTS (SELECT 1 FROM messages h WHERE h.source = m.source "
                "AND h.item_id = m.item_id AND h.hearted = 1) "
                f"OR EXISTS (SELECT 1 FROM messages c WHERE {copy_message_sql('c')} "
                "AND c.item_id = m.item_id))")  # a Hearted copy keeps an item followed too
        for (item_id,) in db.execute(
                kept, (source, watch, source, COPY_WATCH_PREFIX)).fetchall():
            _move_post(db, source, watch, reserved, item_id)
    mine = "(SELECT m.chat_id, m.message_id FROM messages m WHERE m.source = ? AND m.watch = ?)"
    db.execute(f"DELETE FROM heart_users WHERE (chat_id, message_id) IN {mine}", (source, watch))
    db.execute(f"DELETE FROM forwards WHERE (channel_id, channel_msg_id) IN {mine}",
               (source, watch))
    db.execute(f"DELETE FROM messages WHERE (chat_id, message_id) IN {mine}", (source, watch))
    db.execute("DELETE FROM posts WHERE source = ? AND watch = ?", (source, watch))


def _move_post(db: sqlite3.Connection, source: str, old: str, new: str, item_id: str) -> None:
    """File the Post (`messages`, `posts`) of one item under another Watch name; the Hearted
    copies that name the Watch follow. A Post that already exists under `new` (the same item of
    an earlier Watch of that name) keeps its progress; its messages are merged."""
    db.execute("UPDATE messages SET watch = ? WHERE source = ? AND watch = ? AND item_id = ?",
               (new, source, old, item_id))
    db.execute("UPDATE OR IGNORE posts SET watch = ? WHERE source = ? AND watch = ? "
               "AND item_id = ?", (new, source, old, item_id))
    db.execute("DELETE FROM posts WHERE source = ? AND watch = ? AND item_id = ?",
               (source, old, item_id))
    if _table_exists(db, "hearted_copies"):
        _rename_in_copies(db, source, old, new, item_id)


def _rename_in_copies(
    db: sqlite3.Connection, source: str, old: str, new: str, item_id: str | None = None,
) -> None:
    where, args = (" AND item_id = ?", (item_id,)) if item_id is not None else ("", ())
    for item, chat_id, watches, marked in db.execute(
            "SELECT item_id, chat_id, watches, marked FROM hearted_copies "
            f"WHERE source = ?{where}", (source, *args)).fetchall():
        names, marks = json.loads(watches), json.loads(marked)
        if old in names or old in marks:
            db.execute(
                "UPDATE hearted_copies SET watches = ?, marked = ? "
                "WHERE source = ? AND item_id = ? AND chat_id = ?",
                (json.dumps(list(dict.fromkeys(new if n == old else n for n in names))),
                 json.dumps(list(dict.fromkeys(new if n == old else n for n in marks))),
                 source, item, chat_id))


def rename_watch(db: sqlite3.Connection, source: str, old: str, new: str) -> None:
    """Move every Post of the Watch to its new name (`posts` and `messages`; hearts and forward
    records hang on message ids and need no change). Does not commit."""
    if not _table_exists(db, "messages"):
        return
    for table in ("messages", "posts", "dismissed"):
        if _table_exists(db, table):
            db.execute(f"UPDATE {table} SET watch = ? WHERE source = ? AND watch = ?",
                       (new, source, old))
    if _table_exists(db, "hearted_copies"):  # the copies name their Watches
        _rename_in_copies(db, source, old, new)
