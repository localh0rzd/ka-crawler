"""Whole-Watch changes of the state file: removing a Watch with everything stored for it, and
renaming one. Each runs in one SQLite transaction over every table that holds a Watch name
(the Watch list, the Source's own tables, the Post tables of tgpost), so a crash leaves either
the old state or the new one.

Callers: the Orchestrator, between two cycles of the Source (or with no Source running), never
inside a cycle. Telegram is not touched: Posts stay in their chats.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ka_crawler.store import forget_search, rename_search
from md_crawler.store import forget_mydealz_watch, rename_mydealz_watch

from .watchstore import remove_watch_row, rename_watch_row


class StateError(Exception):
    """The change cannot be made; nothing was changed. The message is for the user."""


def _forget(db: sqlite3.Connection, source: str, name: str) -> None:
    if source == "kleinanzeigen":
        forget_search(db, name)
    elif source == "mydealz":
        forget_mydealz_watch(db, name)
    else:
        raise StateError(f"unknown Source {source!r}")


def _rename(db: sqlite3.Connection, source: str, old: str, new: str) -> None:
    if source == "kleinanzeigen":
        rename_search(db, old, new)
    elif source == "mydealz":
        rename_mydealz_watch(db, old, new)
    else:
        raise StateError(f"unknown Source {source!r}")


def _transaction(db_path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(str(db_path), timeout=30.0, isolation_level=None)  # explicit BEGIN
    db.execute("BEGIN IMMEDIATE")
    return db


def forget_watch_state(db_path: Path, source: str, name: str) -> None:
    """Remove the Watch from the list and delete all its state."""
    db = _transaction(db_path)
    try:
        remove_watch_row(db, source, name)
        _forget(db, source, name)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    finally:
        db.close()


def rename_watch_state(db_path: Path, source: str, old: str, new: str) -> None:
    """Rename the Watch (its place in the list stays) and move all its state. Raises
    `StateError`, with nothing changed, when `old` does not exist or `new` is taken. Whatever
    state is left under `new` by a Watch that is gone is deleted first."""
    db = _transaction(db_path)
    try:
        if db.execute("SELECT 1 FROM watches WHERE source = ? AND name = ?",
                      (source, new)).fetchone():
            raise StateError(f"there is already a Watch '{new}'")
        _forget(db, source, new)
        if not rename_watch_row(db, source, old, new):
            raise StateError(f"there is no Watch '{old}' any more")
        _rename(db, source, old, new)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    finally:
        db.close()
