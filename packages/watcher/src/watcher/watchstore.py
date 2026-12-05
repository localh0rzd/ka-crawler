"""Watches and Source settings in the SQLite state file (ADR 0002).

A Watch is stored as the mapping it has in the config (JSON text of one entry of the
`searches:` / `watches:` list), so the one parser that validates the config validates the
database and, later, chat input. This module does not validate: callers parse first, then store.

`enabled_sections()` gives the Source sections in the layout of the old config
(`{"kleinanzeigen": {"searches": [...]}, "mydealz": {"interval": 90, "watches": [...]}}`),
which is also what an export writes and an import reads.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tgpost import ChatCheck, limit_wal

from .sources import SOURCES

_SCHEMA = """
CREATE TABLE IF NOT EXISTS source_settings (
    source TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    settings TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS watches (
    source TEXT NOT NULL,
    name TEXT NOT NULL,
    position INTEGER NOT NULL,
    body TEXT NOT NULL,
    paused INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (source, name)
);
CREATE TABLE IF NOT EXISTS chat_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS known_chats (
    chat_id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    linked_chat_id INTEGER,
    usable INTEGER NOT NULL,
    check_result TEXT NOT NULL,
    report_chat_id INTEGER,
    report_message_id INTEGER,
    remembered INTEGER NOT NULL DEFAULT 0
);
"""

GONE = frozenset({"left", "kicked"})  # the statuses of a bot that is no longer in a chat


def numeric_chat_id(value: int | str | None) -> int | None:
    """The number of a chat id as Telegram reports it in updates: a number, or a string of
    digits as a quoted YAML value gives (`"-100123"`). A `@name` has none."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip())
    return None


CHAT_KEYS = ("admin_chat_id", "default_chat_id")  # the keys of `chat_settings` (ADR 0003)
HEARTED_CHAT_KEY = "hearted_chat_id"  # set from the Admin chat only, never from the config file
SETTING_KEYS = (*CHAT_KEYS, HEARTED_CHAT_KEY)


@dataclass(frozen=True)
class HeartedChat:
    """The Hearted chat as the Source that posts there needs it: its id and, for a channel with
    a linked discussion group (Comments mode), that group's id."""

    chat_id: int
    linked_id: int | None = None


@dataclass(frozen=True)
class KnownChat:
    """A channel or group the bot was added to and reported to the Admin chat: the last check
    result, where its report message is (to edit it in place) and whether the Admin chose to
    keep it."""

    chat_id: int
    check: ChatCheck
    report_chat_id: int | None = None
    report_message_id: int | None = None
    remembered: bool = False

    @property
    def usable(self) -> bool:
        return self.check.ok

    @property
    def hearted_usable(self) -> bool:
        """It can be the Hearted chat (`ChatCheck.hearted_ok`)."""
        return self.check.hearted_ok

    @property
    def title(self) -> str:
        return self.check.title

    @property
    def gone(self) -> bool:
        """The bot is no longer in the chat."""
        return self.check.status in GONE


def _known(row: tuple[Any, ...]) -> KnownChat:
    return KnownChat(row[0], ChatCheck.from_dict(json.loads(row[1])), row[2], row[3], bool(row[4]))


_KNOWN_COLUMNS = "chat_id, check_result, report_chat_id, report_message_id, remembered"


def _has_paused(db: sqlite3.Connection) -> bool:
    return any(row[1] == "paused" for row in db.execute("PRAGMA table_info(watches)"))


@dataclass(frozen=True)
class SourceImport:
    """What an import writes for one Source: new Source-level settings (None: unchanged), the
    Watches to add or replace, and the paused flags to set (name -> paused)."""

    source: str
    settings: Mapping[str, Any] | None = None
    watches: Sequence[Mapping[str, Any]] = field(default_factory=tuple)
    paused: Mapping[str, bool] = field(default_factory=dict)


def _read_sections(
    db: sqlite3.Connection, *, enabled_only: bool = True, with_paused: bool = False,
    mark_paused: bool = False,
) -> dict[str, dict[str, Any]]:
    """`with_paused`: the paused Watches stay in their lists (what the Admin chat shows and
    exports); without it they are left out, which is how a running Source stops polling them.
    `mark_paused` (implies `with_paused`): a paused Watch carries `paused: true`, as in an
    export."""
    with_paused = with_paused or mark_paused
    sections: dict[str, dict[str, Any]] = {}
    where = "WHERE enabled = 1" if enabled_only else ""
    keep = "" if with_paused or not _has_paused(db) else "AND paused = 0"
    for source, settings in db.execute(
        f"SELECT source, settings FROM source_settings {where} ORDER BY rowid"
    ):
        section: dict[str, Any] = json.loads(settings)
        watches: list[Any] = []
        for body, paused in db.execute(
            f"SELECT body, {'paused' if mark_paused else '0'} FROM watches "
            f"WHERE source = ? {keep} ORDER BY position", (source,)
        ):
            watch = json.loads(body)
            if paused:
                watch["paused"] = True
            watches.append(watch)
        section[SOURCES[source].watch_key] = watches
        sections[source] = section
    return sections


def _read_chats(db: sqlite3.Connection) -> dict[str, Any]:
    return {key: json.loads(value) for key, value in db.execute(
        "SELECT key, value FROM chat_settings ORDER BY key") if key in SETTING_KEYS}


class WatchStore:
    """Creates its tables on construction, on a connection of its own (WAL, like the other
    stores). Every write is its own transaction."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)  # the state file (`:memory:` for tests)
        self._db = sqlite3.connect(str(path), timeout=30.0)
        self._db.execute("PRAGMA journal_mode=WAL")  # no-op for :memory:
        limit_wal(self._db)
        self._db.executescript(_SCHEMA)
        if not _has_paused(self._db):  # a state file from before Watches could be paused
            self._db.execute("ALTER TABLE watches ADD COLUMN paused INTEGER NOT NULL DEFAULT 0")
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> WatchStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @staticmethod
    def peek(path: Path | str) -> dict[str, dict[str, Any]] | None:
        """The enabled sections of a state file (paused Watches left out), read-only and without
        creating anything. None when the file is missing, has no Watch tables or holds no Watches or settings."""
        path = Path(path)
        if not path.exists():
            return None
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30.0)
        try:
            if db.execute("SELECT count(*) FROM source_settings").fetchone()[0] == 0 and \
                    db.execute("SELECT count(*) FROM watches").fetchone()[0] == 0:
                return None
            return _read_sections(db)
        except sqlite3.OperationalError:  # no such table: a state file from before
            return None
        finally:
            db.close()

    @staticmethod
    def peek_chats(path: Path | str) -> dict[str, Any]:
        """The stored chat settings (`CHAT_KEYS`), read-only and without creating anything.
        Empty when the file is missing or from before they existed."""
        path = Path(path)
        if not path.exists():
            return {}
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30.0)
        try:
            return _read_chats(db)
        except sqlite3.OperationalError:  # no such table: a state file from before
            return {}
        finally:
            db.close()

    def chat_settings(self) -> dict[str, Any]:
        """The Admin chat id and the default chat id, as far as they are set (each an int or an
        `@name`). Not validated here: `watcher.config` parses what it reads."""
        return _read_chats(self._db)

    def first_run_pending(self, source: str, name: str) -> bool:
        """True when the Watch has never been seeded (and no silent re-seed is waiting): its first
        run is still to come. Reads the Source's own tables of the same state file."""
        return SOURCES[source].first_run_pending(self._db, name)

    def default_chat_id(self) -> int | None:
        """The default chat as a number (None: not set, or a `@name`)."""
        return numeric_chat_id(self.chat_settings().get("default_chat_id"))

    def hearted_chat(self) -> HeartedChat | None:
        """The Hearted chat (None: not set), with the discussion group its Known chat has now."""
        chat_id = numeric_chat_id(self.chat_settings().get(HEARTED_CHAT_KEY))
        if chat_id is None:
            return None
        known = self.known_chat(chat_id)
        return HeartedChat(chat_id, known.check.linked_id if known is not None else None)

    def set_chat_setting(self, key: str, value: int | str | None) -> None:
        """Set one of the chat settings (`SETTING_KEYS`); None clears it."""
        if key not in SETTING_KEYS:
            raise ValueError(f"unknown chat setting {key!r}")
        with self._db:
            if value is None:
                self._db.execute("DELETE FROM chat_settings WHERE key = ?", (key,))
            else:
                self._db.execute(
                    "INSERT INTO chat_settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, json.dumps(value)),
                )

    def import_chats(self, values: Mapping[str, int | str]) -> None:
        """Store chat settings that the database does not have yet (an existing one stays),
        in one transaction."""
        with self._db:
            for key, value in values.items():
                if key not in CHAT_KEYS:
                    raise ValueError(f"unknown chat setting {key!r}")
                self._db.execute(
                    "INSERT OR IGNORE INTO chat_settings (key, value) VALUES (?, ?)",
                    (key, json.dumps(value)),
                )

    # ---- Known chats (ADR 0003) --------------------------------------------------------------
    def known_chat(self, chat_id: int) -> KnownChat | None:
        row = self._db.execute(
            f"SELECT {_KNOWN_COLUMNS} FROM known_chats WHERE chat_id = ?", (chat_id,)).fetchone()
        return _known(row) if row else None

    def known_chats(self) -> list[KnownChat]:
        """Every Known chat, in the order they were first reported."""
        return [_known(row) for row in self._db.execute(
            f"SELECT {_KNOWN_COLUMNS} FROM known_chats ORDER BY rowid")]

    def known_chats_linked_to(self, group_id: int) -> list[KnownChat]:
        """The Known channels whose discussion group is `group_id`."""
        return [_known(row) for row in self._db.execute(
            f"SELECT {_KNOWN_COLUMNS} FROM known_chats WHERE linked_chat_id = ? ORDER BY rowid",
            (group_id,))]

    def save_known_chat(self, chat_id: int, check: ChatCheck) -> None:
        """Store the result of a check (a new Known chat, or the new result of one: its report
        message and whether it is remembered stay)."""
        with self._db:
            self._db.execute(
                "INSERT INTO known_chats (chat_id, kind, title, linked_chat_id, usable, "
                "check_result) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(chat_id) DO UPDATE SET "
                "kind = excluded.kind, title = excluded.title, "
                "linked_chat_id = excluded.linked_chat_id, usable = excluded.usable, "
                "check_result = excluded.check_result",
                (chat_id, check.kind, check.title, check.linked_id, int(check.ok),
                 json.dumps(check.to_dict())),
            )

    def set_report_message(self, chat_id: int, in_chat: int, message_id: int) -> None:
        """Where the report of the chat is (in the Admin chat `in_chat`)."""
        with self._db:
            self._db.execute(
                "UPDATE known_chats SET report_chat_id = ?, report_message_id = ? "
                "WHERE chat_id = ?", (in_chat, message_id, chat_id))

    def set_remembered(self, chat_id: int) -> None:
        with self._db:
            self._db.execute(
                "UPDATE known_chats SET remembered = 1 WHERE chat_id = ?", (chat_id,))

    def forget_known_chat(self, chat_id: int) -> bool:
        with self._db:
            return self._db.execute(
                "DELETE FROM known_chats WHERE chat_id = ?", (chat_id,)).rowcount > 0

    def is_empty(self) -> bool:
        """No Watches and no Source settings yet: the state of a database before the one-time
        import of the YAML sections."""
        return all(
            self._db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
            for table in ("source_settings", "watches")
        )

    def import_sections(self, sections: Mapping[str, Mapping[str, Any]]) -> None:
        """Store the Source sections of the config in one transaction (all or nothing). Every
        given section is enabled. Only into an empty store."""
        with self._db:
            if not self.is_empty():
                raise ValueError("the store is not empty")
            for source, section in sections.items():
                watch_key = SOURCES[source].watch_key
                settings = {k: v for k, v in section.items() if k != watch_key}
                self._db.execute(
                    "INSERT INTO source_settings (source, enabled, settings) VALUES (?, 1, ?)",
                    (source, json.dumps(settings)),
                )
                for position, watch in enumerate(section.get(watch_key) or []):
                    self._db.execute(
                        "INSERT INTO watches (source, name, position, body) VALUES (?, ?, ?, ?)",
                        (source, watch["name"], position, json.dumps(watch)),
                    )

    def enabled_sections(self) -> dict[str, dict[str, Any]]:
        """Settings and Watches of every enabled Source, in the layout of the config, without
        the paused Watches: this is what a Source runs."""
        return _read_sections(self._db)

    def all_sections(self) -> dict[str, dict[str, Any]]:
        """Like `enabled_sections`, but including the Sources that are switched off and the
        paused Watches (what `/list` shows; see `export_sections` for an export)."""
        return _read_sections(self._db, enabled_only=False, with_paused=True)

    def export_sections(self) -> dict[str, dict[str, Any]]:
        """`all_sections` as an export writes it: a paused Watch carries `paused: true`, so that
        restoring the file keeps it paused."""
        return _read_sections(self._db, enabled_only=False, mark_paused=True)

    def watches(self, source: str) -> list[dict[str, Any]]:
        """The Watches of the Source (paused ones included), in order; empty when it has none."""
        return list(self.all_sections().get(source, {}).get(SOURCES[source].watch_key, []))

    def paused_names(self, source: str) -> set[str]:
        return {name for (name,) in self._db.execute(
            "SELECT name FROM watches WHERE source = ? AND paused = 1", (source,))}

    def set_paused(self, source: str, name: str, paused: bool) -> bool:
        """False when there is no such Watch."""
        with self._db:
            return self._db.execute(
                "UPDATE watches SET paused = ? WHERE source = ? AND name = ?",
                (int(paused), source, name),
            ).rowcount > 0

    def is_enabled(self, source: str) -> bool:
        row = self._db.execute(
            "SELECT enabled FROM source_settings WHERE source = ?", (source,)
        ).fetchone()
        return bool(row and row[0])

    def _ensure_source(self, source: str) -> None:
        self._db.execute("INSERT OR IGNORE INTO source_settings (source) VALUES (?)", (source,))

    def set_enabled(self, source: str, enabled: bool) -> None:
        with self._db:
            self._ensure_source(source)
            self._db.execute(
                "UPDATE source_settings SET enabled = ? WHERE source = ?", (int(enabled), source)
            )

    def set_settings(self, source: str, settings: Mapping[str, Any]) -> None:
        """Replace the Source-level settings (the section's keys other than the Watch list)."""
        with self._db:
            self._set_settings(source, settings)

    def _set_settings(self, source: str, settings: Mapping[str, Any]) -> None:
        self._ensure_source(source)
        self._db.execute(
            "UPDATE source_settings SET settings = ? WHERE source = ?",
            (json.dumps(dict(settings)), source),
        )

    def upsert_watch(self, source: str, watch: Mapping[str, Any]) -> None:
        """Add a Watch (a new Source is created enabled) or replace the one of that name, which
        keeps its place in the list."""
        with self._db:
            self._upsert(source, watch)

    def _upsert(self, source: str, watch: Mapping[str, Any]) -> None:
        self._ensure_source(source)
        body = json.dumps(dict(watch))
        updated = self._db.execute(
            "UPDATE watches SET body = ? WHERE source = ? AND name = ?",
            (body, source, watch["name"]),
        )
        if updated.rowcount == 0:
            self._db.execute(
                "INSERT INTO watches (source, name, position, body) VALUES "
                "(?, ?, (SELECT COALESCE(MAX(position), -1) + 1 FROM watches WHERE source = ?), ?)",
                (source, watch["name"], source, body),
            )

    def apply_import(self, imports: Sequence[SourceImport]) -> None:
        """Write the settings, Watches and paused flags of every Source in one transaction:
        all of it, or nothing."""
        with self._db:
            for item in imports:
                if item.settings is not None:
                    self._set_settings(item.source, item.settings)
                for watch in item.watches:
                    self._upsert(item.source, watch)
                for name, paused in item.paused.items():
                    self._db.execute(
                        "UPDATE watches SET paused = ? WHERE source = ? AND name = ?",
                        (int(paused), item.source, name),
                    )

    def remove_watch(self, source: str, name: str) -> bool:
        with self._db:
            return self._db.execute(
                "DELETE FROM watches WHERE source = ? AND name = ?", (source, name)
            ).rowcount > 0


def remove_watch_row(db: sqlite3.Connection, source: str, name: str) -> None:
    """Part of a larger transaction (no commit): see `watcher.state`."""
    db.execute("DELETE FROM watches WHERE source = ? AND name = ?", (source, name))


def rename_watch_row(db: sqlite3.Connection, source: str, old: str, new: str) -> bool:
    """Part of a larger transaction (no commit). The Watch keeps its place in the list and its
    paused flag. False when there is no Watch `old`; raises `sqlite3.IntegrityError` when `new`
    exists."""
    row = db.execute(
        "SELECT body FROM watches WHERE source = ? AND name = ?", (source, old)).fetchone()
    if row is None:
        return False
    body = json.loads(row[0])
    body["name"] = new
    db.execute("UPDATE watches SET name = ?, body = ? WHERE source = ? AND name = ?",
               (new, json.dumps(body), source, old))
    return True
