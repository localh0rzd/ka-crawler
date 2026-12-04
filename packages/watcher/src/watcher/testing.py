"""Fake Sources for Orchestrator tests (real threads, tiny real intervals)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from tgpost import ChatUse, Post, PostKey
from watcher.source import Heart, SourceContext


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

    def poll(self) -> None:
        src = self.source
        src.polls += 1
        src.next_due = self.ctx.clock() + src.interval
        if src.on_poll is not None:
            src.on_poll(self)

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
        close_error: Exception | None = None,
    ) -> None:
        self.name = name
        self.interval = interval
        self.on_poll = on_poll
        self.close_error = close_error  # raised by every session's close()
        self.next_due = 0.0
        self.polls = 0
        self.rechecks = 0
        self.opens = 0
        self.closed_sessions = 0
        self.closed = False
        self.prepared = False
        self.hearts: list[Heart] = []

    def chat_uses(self) -> Sequence[ChatUse]:
        return []

    def prepare(self, db_path: Path, sleep: Callable[[float], None]) -> None:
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
