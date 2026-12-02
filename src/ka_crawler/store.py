"""SQLite state: which listings were seen / matched / notified per search."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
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
    post_ids: tuple[int, ...] = ()  # channel message ids of the post (comments mode)
    url: str | None = None  # listing page, so a recheck needs no search results page
    watched: bool = False  # a message of the post was hearted: re-fetch every cycle


@dataclass(frozen=True)
class SentMessage:
    """One Telegram message of a listing's post, as stored in the message map.

    `role` is "album" (photo slot `pos`), "header" (text header / first text chunk),
    "desc" (description chunk `pos`) or "extra" (extra photo `pos`). `photo_url` is the
    listing photo the message shows (album / extra), `text` the caption or text sent.
    """

    chat_id: int
    message_id: int
    role: str
    pos: int
    photo_url: str | None = None
    text: str | None = None


_ROLE_ORDER = "CASE role WHEN 'header' THEN 0 WHEN 'album' THEN 1 WHEN 'desc' THEN 2 ELSE 3 END"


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
                search_name TEXT NOT NULL,
                ad_id TEXT NOT NULL,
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
            CREATE INDEX IF NOT EXISTS messages_by_listing ON messages (search_name, ad_id);
            """
        )
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(listings)")}
        if "album_sent" not in columns:  # databases created before partial-send tracking
            self._db.execute("ALTER TABLE listings ADD COLUMN album_sent INTEGER NOT NULL DEFAULT 0")
            self._db.execute("ALTER TABLE listings ADD COLUMN chunks_sent INTEGER NOT NULL DEFAULT 0")
        if "post_ids" not in columns:  # databases created before channel comments
            self._db.execute("ALTER TABLE listings ADD COLUMN post_ids TEXT")
        if "watched" not in columns:  # databases created before posted listings were updated
            self._db.execute("ALTER TABLE listings ADD COLUMN url TEXT")
            self._db.execute("ALTER TABLE listings ADD COLUMN watched INTEGER NOT NULL DEFAULT 0")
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
            "SELECT teaser_hash, desc_hash, matched, notified, album_sent, chunks_sent, post_ids, "
            "url, watched FROM listings "
            "WHERE search_name = ? AND ad_id = ?",
            (search_name, ad_id),
        ).fetchone()
        if row is None:
            return None
        return Record(
            search_name, ad_id, row[0], row[1],
            None if row[2] is None else bool(row[2]), bool(row[3]),
            bool(row[4]), row[5],
            tuple(int(x) for x in row[6].split(",")) if row[6] else (),
            row[7], bool(row[8]),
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
        post_ids: tuple[int, ...] | None = None,
        url: str | None = None,
        messages: Iterable[SentMessage] = (),
    ) -> None:
        """Upsert a record. `album_sent` / `chunks_sent` / `post_ids` / `url` left as None keep
        their stored value. `messages` are added to the message map in the same transaction."""
        now = _now()
        self._db.execute(
            """
            INSERT INTO listings (search_name, ad_id, teaser_hash, desc_hash, matched,
                                  notified, first_seen, last_seen, notified_at,
                                  album_sent, chunks_sent, post_ids, url)
            VALUES (:search, :ad, :teaser, :desc, :matched, :notified, :now, :now, :notified_at,
                    COALESCE(:album, 0), COALESCE(:chunks, 0), :posts, :url)
            ON CONFLICT (search_name, ad_id) DO UPDATE SET
                teaser_hash = excluded.teaser_hash,
                desc_hash = excluded.desc_hash,
                matched = excluded.matched,
                notified = excluded.notified,
                last_seen = excluded.last_seen,
                notified_at = COALESCE(excluded.notified_at, notified_at),
                album_sent = COALESCE(:album, album_sent),
                chunks_sent = COALESCE(:chunks, chunks_sent),
                post_ids = COALESCE(:posts, post_ids),
                url = COALESCE(:url, url)
            """,
            {
                "search": search_name, "ad": ad_id, "teaser": teaser_hash, "desc": desc_hash,
                "matched": None if matched is None else int(matched),
                "notified": int(notified), "now": now,
                "notified_at": now if notified else None,
                "album": None if album_sent is None else int(album_sent),
                "chunks": chunks_sent,
                "posts": ",".join(map(str, post_ids)) if post_ids else None,
                "url": url,
            },
        )
        self._add_messages(search_name, ad_id, messages)
        self._db.commit()

    # ---- message map ---------------------------------------------------------------------
    def _add_messages(self, search_name: str, ad_id: str, messages: Iterable[SentMessage]) -> None:
        for m in messages:
            self._db.execute(
                "INSERT INTO messages (chat_id, message_id, search_name, ad_id, role, pos, "
                "photo_url, text) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (chat_id, message_id) DO UPDATE SET search_name = excluded.search_name, "
                "ad_id = excluded.ad_id, role = excluded.role, pos = excluded.pos, "
                "photo_url = excluded.photo_url, text = excluded.text",
                (m.chat_id, m.message_id, search_name, ad_id, m.role, m.pos, m.photo_url, m.text),
            )

    def add_messages(self, search_name: str, ad_id: str, messages: Iterable[SentMessage]) -> None:
        self._add_messages(search_name, ad_id, messages)
        self._db.commit()

    def messages(self, search_name: str, ad_id: str) -> list[SentMessage]:
        rows = self._db.execute(
            "SELECT chat_id, message_id, role, pos, photo_url, text FROM messages "
            f"WHERE search_name = ? AND ad_id = ? ORDER BY {_ROLE_ORDER}, pos",
            (search_name, ad_id),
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

    def delete_messages(self, search_name: str, ad_id: str) -> None:
        self._db.execute(
            "DELETE FROM heart_users WHERE (chat_id, message_id) IN "
            "(SELECT chat_id, message_id FROM messages WHERE search_name = ? AND ad_id = ?)",
            (search_name, ad_id),
        )
        self._db.execute(
            "DELETE FROM messages WHERE search_name = ? AND ad_id = ?", (search_name, ad_id)
        )
        self._db.commit()

    def clear_post(self, search_name: str, ad_id: str) -> None:
        """The post was deleted: forget it was sent (the listing stays watched)."""
        self._db.execute(
            "UPDATE listings SET matched = 0, notified = 0, album_sent = 0, chunks_sent = 0, "
            "post_ids = NULL WHERE search_name = ? AND ad_id = ?",
            (search_name, ad_id),
        )
        self._db.commit()

    # ---- reactions / watching ------------------------------------------------------------
    def set_hearted(self, chat_id: int, message_id: int, hearted: bool) -> None:
        """Record a heart (or its removal) on a mapped message and update the listing's flag.

        Hearting makes the listing watched; it stops being watched when a heart is removed and
        no message of the listing is hearted any more. Unmapped messages are ignored.
        """
        row = self._db.execute(
            "SELECT search_name, ad_id FROM messages WHERE chat_id = ? AND message_id = ?",
            (chat_id, message_id),
        ).fetchone()
        if row is None:
            return
        search_name, ad_id = row
        self._db.execute(
            "UPDATE messages SET hearted = ? WHERE chat_id = ? AND message_id = ?",
            (int(hearted), chat_id, message_id),
        )
        if hearted:
            watched = True
        else:
            watched = self._db.execute(
                "SELECT 1 FROM messages WHERE search_name = ? AND ad_id = ? AND hearted = 1",
                (search_name, ad_id),
            ).fetchone() is not None
        self._db.execute(
            "UPDATE listings SET watched = ? WHERE search_name = ? AND ad_id = ?",
            (int(watched), search_name, ad_id),
        )
        self._db.commit()

    def set_user_heart(self, chat_id: int, message_id: int, user_id: int, hearted: bool) -> None:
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
        self.set_hearted(chat_id, message_id, any_left)

    def delete_forward(self, channel_id: int, channel_msg_id: int) -> None:
        self._db.execute(
            "DELETE FROM forwards WHERE channel_id = ? AND channel_msg_id = ?",
            (channel_id, channel_msg_id),
        )
        self._db.commit()

    def set_watched(self, search_name: str, ad_id: str, watched: bool) -> None:
        self._db.execute(
            "UPDATE listings SET watched = ? WHERE search_name = ? AND ad_id = ?",
            (int(watched), search_name, ad_id),
        )
        self._db.commit()

    def watched(self, search_name: str) -> list[Record]:
        ids = self._db.execute(
            "SELECT ad_id FROM listings WHERE search_name = ? AND watched = 1 ORDER BY ad_id",
            (search_name,),
        ).fetchall()
        records = (self.get(search_name, row[0]) for row in ids)
        return [r for r in records if r is not None]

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
