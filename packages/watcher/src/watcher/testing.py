"""Fake Sources for Orchestrator tests (real threads, tiny real intervals)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from tgpost import ChatUse, Post, PostKey
from watchconfig import ConfigError
from watcher.source import CategoryNode, Change, Heart, Place, SourceContext


def wait_until(cond: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.005)


class FakeSession:
    def __init__(self, source: FakeSource, ctx: SourceContext) -> None:
        self.source = source
        self.ctx = ctx

    def due_at(self) -> float:
        return self.source.next_due

    def apply_hearts(self, hearts: Sequence[Heart]) -> None:
        self.source.hearts.extend(hearts)

    def apply_changes(self, section: Mapping[str, Any], changes: Sequence[Change]) -> None:
        src = self.source
        if src.in_poll:
            src.applied_during_poll = True
        if src.apply_error is not None:
            raise src.apply_error
        src.applied.append((section, list(changes)))

    def poll(self) -> None:
        src = self.source
        src.polls += 1
        src.next_due = self.ctx.clock() + src.interval
        src.in_poll = True
        try:
            if src.on_poll is not None:
                src.on_poll(self)
        finally:
            src.in_poll = False

    def recheck(self) -> None:
        self.source.rechecks += 1

    def download(self, url: str) -> bytes:
        return url.encode()

    def close(self) -> None:
        self.source.closed_sessions += 1
        if self.source.close_error is not None:
            raise self.source.close_error


class FakeSource:
    """Polls every `interval` seconds; `on_poll` lets a test make it slow, crash or post."""

    def __init__(
        self, name: str, *, interval: float = 0.005,
        on_poll: Callable[[FakeSession], None] | None = None,
        close_error: Exception | None = None, uses: Sequence[ChatUse] = (),
        prepare_error: Exception | None = None,
    ) -> None:
        self.name = name
        self.interval = interval
        self.on_poll = on_poll
        self.close_error = close_error  # raised by every session's close()
        self.uses = list(uses)  # the chats the startup check covers
        self.prepare_error = prepare_error
        self.next_due = 0.0
        self.polls = 0
        self.rechecks = 0
        self.opens = 0
        self.closed_sessions = 0
        self.closed = False
        self.prepared = False
        self.hearts: list[Heart] = []
        self.applied: list[tuple[Mapping[str, Any], list[Change]]] = []  # apply_changes calls
        self.applied_during_poll = False  # must stay False: changes arrive between cycles
        self.apply_error: Exception | None = None  # raised by apply_changes
        self.in_poll = False
        self.check_error: Exception | None = None  # raised by check_watch (a ConfigError)
        self.check_lines: list[str] = []  # what check_watch returns
        self.checks: list[tuple[Mapping[str, Any], str]] = []  # check_watch calls
        self.places: dict[str, list[Place]] = {}  # suggest_places: city (lower case) -> places
        self.place_error: Exception | None = None  # raised by suggest_places (a ConfigError)
        self.place_queries: list[str] = []  # suggest_places calls
        self.categories: dict[int, CategoryNode] = {}  # category_tree: the tree by id
        self.category_error: Exception | None = None  # raised by category_tree (a ConfigError)
        self.tree_fetches = 0  # category_tree calls

    def check_watch(
        self, section: Mapping[str, Any], name: str, sleep: Callable[[float], None]
    ) -> list[str]:
        self.checks.append((section, name))
        if self.check_error is not None:
            raise self.check_error
        return list(self.check_lines)

    def suggest_places(self, query: str, sleep: Callable[[float], None]) -> list[Place]:
        self.place_queries.append(query)
        if self.place_error is not None:
            raise self.place_error
        return list(self.places.get(query.lower(), []))

    def category_tree(self, sleep: Callable[[float], None]) -> dict[int, CategoryNode]:
        self.tree_fetches += 1
        if self.category_error is not None:
            raise self.category_error
        return dict(self.categories)

    def chat_uses(self) -> Sequence[ChatUse]:
        return self.uses

    def prepare(self, db_path: Path, sleep: Callable[[float], None]) -> None:
        if self.prepare_error is not None:
            raise self.prepare_error
        self.prepared = True

    def open(self, ctx: SourceContext) -> FakeSession:
        self.opens += 1
        self.next_due = 0.0
        return FakeSession(self, ctx)

    def close(self) -> None:
        self.closed = True

    def dry_run(self, *, sleep: Callable[[float], None], out: Callable[[str], None]) -> None:
        out(f"{self.name}: dry run")


def post_once(chat: int, key: PostKey) -> Callable[[FakeSession], None]:
    """An `on_poll` that sends one text-only Post on the first poll."""
    done = threading.Event()

    def on_poll(session: FakeSession) -> None:
        if not done.is_set():
            done.set()
            session.ctx.telegram.send_post(chat, key, Post((), "Title", "body", "https://x/1"))

    return on_poll
