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

from .sources import SOURCES, SourceSpec
from .watchstore import remove_watch_row, rename_watch_row


class StateError(Exception):
    """The change cannot be made; nothing was changed. The message is for the user."""


def _spec(source: str) -> SourceSpec:
    spec = SOURCES.get(source)
    if spec is None:
        raise StateError(f"unknown Source {source!r}")
    return spec


def reseed_watch_state(db_path: Path, source: str, name: str) -> None:
    """Forget what the Watch has seen, so its next scan seeds it silently (the flag is stored
    with it). For a Source with no session to do it: off, stopping, or without a Watch to run.
    A Watch that does not exist (any more) is left alone."""
    db = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        exists = db.execute("SELECT 1 FROM watches WHERE source = ? AND name = ?",
                            (source, name)).fetchone() is not None
    finally:
        db.close()
    if not exists:
        return
    _spec(source).reseed(db_path, name)


def _transaction(db_path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(str(db_path), timeout=30.0, isolation_level=None)  # explicit BEGIN
    db.execute("BEGIN IMMEDIATE")
    return db


def forget_watch_state(db_path: Path, source: str, name: str) -> None:
    """Remove the Watch from the list and delete all its state."""
    db = _transaction(db_path)
    try:
        remove_watch_row(db, source, name)
        _spec(source).forget(db, name)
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
        _spec(source).forget(db, new)
        if not rename_watch_row(db, source, old, new):
            raise StateError(f"there is no Watch '{old}' any more")
        _spec(source).rename(db, old, new)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    finally:
        db.close()


def first_run_pending(db_path: Path, source: str, name: str) -> bool:
    """True when the Watch has never been seeded (and no silent re-seed is waiting): its first
    run is still to come."""
    db = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        return _spec(source).first_run_pending(db, name)
    finally:
        db.close()
