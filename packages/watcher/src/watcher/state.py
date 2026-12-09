"""Whole-Watch changes of the state file: removing a Watch with everything stored for it, and
renaming one. Each runs in one SQLite transaction over every table that holds a Watch name
(the Watch list, the Source's own tables, the Post tables of tgpost), so a crash leaves either
the old state or the new one.

Callers: the Orchestrator, between two cycles of the Source (or with no Source running), never
inside a cycle. Telegram is not touched: Posts stay in their chats.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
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


def followed_count(db_path: Path, source: str, name: str | None = None) -> int:
    """How many Hearted items are followed: those the Watch `name` posted, or (`name` None) all
    of the Source. 0 when the state file does not exist yet."""
    if not db_path.exists():
        return 0
    db = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        return _spec(source).followed(db, name)
    except sqlite3.Error:
        return 0
    finally:
        db.close()


def _read(db_path: Path, query: Callable[[sqlite3.Connection], int]) -> int:
    if not db_path.exists():
        return 0
    db = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        return query(db)
    except sqlite3.Error:
        return 0
    finally:
        db.close()


def _copy_rows(db: sqlite3.Connection, source: str, chat_id: int, stopped: int) -> int:
    has = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'hearted_copies'")
    if has.fetchone() is None:
        return 0
    return int(db.execute(
        "SELECT COUNT(*) FROM hearted_copies WHERE source = ? AND chat_id = ? AND stopped = ?",
        (source, chat_id, stopped)).fetchone()[0])


def stopped_copies(db_path: Path, source: str, chat_id: int) -> int:
    """How many Hearted copies of the Source in the Hearted chat `chat_id` were stopped and still
    have to be ended. Copies in a former Hearted chat are not counted: nothing touches them."""
    return _read(db_path, lambda db: _copy_rows(db, source, chat_id, 1))


def pending_dismissals(db_path: Path, source: str) -> int:
    """How many Posts of the Source a 💩 dismissed and that still have to be deleted."""
    def count(db: sqlite3.Connection) -> int:
        has = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'dismissed'")
        if has.fetchone() is None:
            return 0
        return int(db.execute("SELECT COUNT(*) FROM dismissed WHERE source = ? AND done = 0",
                              (source,)).fetchone()[0])
    return _read(db_path, count)


def copy_backlog(db_path: Path, chat_id: int) -> int:
    """How many Hearted items still have to be copied into the Hearted chat `chat_id`: the
    followed items of every Source that have no copy there yet (one that is begun counts as
    copied: it is finished from its stored progress)."""
    total = 0
    for source in SOURCES:
        followed = followed_count(db_path, source)
        have = _read(db_path, lambda db: _copy_rows(db, source, chat_id, 0))
        total += max(0, followed - have)
    return total


def forget_watch_state(db_path: Path, source: str, name: str) -> None:
    """Remove the Watch from the list and delete its state, except what a Hearted item needs: a
    Hearted item is followed whatever happens to its Watch, so its record and Message map stay
    (under the removed Watch's name) and it is re-checked and its Post edited as before."""
    db = _transaction(db_path)
    try:
        remove_watch_row(db, source, name)
        _spec(source).forget(db, name, True)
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
        _spec(source).forget(db, new, False)
        if not rename_watch_row(db, source, old, new):
            raise StateError(f"there is no Watch '{old}' any more")
        _spec(source).rename(db, old, new)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    finally:
        db.close()

