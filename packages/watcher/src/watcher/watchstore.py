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
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# the key of each Source's section that holds its Watches
WATCH_KEYS = {"kleinanzeigen": "searches", "mydealz": "watches"}

# the keys of a Watch that decide what its Source reads from the site: a change re-seeds the Watch
# (mydealz reads the same pages for every Watch, so nothing there)
FETCH_KEYS = {
    "kleinanzeigen": ("term", "location", "location_id", "radius_km", "categories"),
    "mydealz": (),
}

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
    PRIMARY KEY (source, name)
);
"""


def _read_sections(
    db: sqlite3.Connection, *, enabled_only: bool = True
) -> dict[str, dict[str, Any]]:
    sections: dict[str, dict[str, Any]] = {}
    where = "WHERE enabled = 1" if enabled_only else ""
    for source, settings in db.execute(
        f"SELECT source, settings FROM source_settings {where} ORDER BY rowid"
    ):
        section: dict[str, Any] = json.loads(settings)
        section[WATCH_KEYS[source]] = [
            json.loads(body) for (body,) in db.execute(
                "SELECT body FROM watches WHERE source = ? ORDER BY position", (source,)
            )
        ]
        sections[source] = section
    return sections


class WatchStore:
    """Creates its tables on construction, on a connection of its own (WAL, like the other
    stores). Every write is its own transaction."""

    def __init__(self, path: Path | str) -> None:
        self._db = sqlite3.connect(str(path), timeout=30.0)
        self._db.execute("PRAGMA journal_mode=WAL")  # no-op for :memory:
        self._db.executescript(_SCHEMA)
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> WatchStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @staticmethod
    def peek(path: Path | str) -> dict[str, dict[str, Any]] | None:
        """The enabled sections of a state file, read-only and without creating anything.
        None when the file is missing, has no Watch tables or holds no Watches or settings."""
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
                watch_key = WATCH_KEYS[source]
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
        """Settings and Watches of every enabled Source, in the layout of the config."""
        return _read_sections(self._db)

    def all_sections(self) -> dict[str, dict[str, Any]]:
        """Like `enabled_sections`, but including the Sources that are switched off (what an
        export writes, so that a backup keeps them)."""
        return _read_sections(self._db, enabled_only=False)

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
            self._ensure_source(source)
            self._db.execute(
                "UPDATE source_settings SET settings = ? WHERE source = ?",
                (json.dumps(dict(settings)), source),
            )

    def upsert_watch(self, source: str, watch: Mapping[str, Any]) -> None:
        """Add a Watch (a new Source is created enabled) or replace the one of that name, which
        keeps its place in the list."""
        with self._db:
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

    def remove_watch(self, source: str, name: str) -> bool:
        with self._db:
            return self._db.execute(
                "DELETE FROM watches WHERE source = ? AND name = ?", (source, name)
            ).rowcount > 0
