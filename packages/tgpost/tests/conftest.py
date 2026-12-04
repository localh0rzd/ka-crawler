"""Fixtures for tgpost: a fake Bot API, a fake clock and an in-memory Post store."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tgpost import Poster, PostStore
from tgpost.testing import TOKEN, FakeClock, FakeTelegram
import sqlite3

SOURCE = "test-source"


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def clock(tg: FakeTelegram) -> FakeClock:
    tg.clock = FakeClock()
    return tg.clock


@pytest.fixture
def db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(":memory:")
    yield conn
    conn.close()


@pytest.fixture
def store(db: sqlite3.Connection) -> PostStore:
    return PostStore(db)


@pytest.fixture
def hearted_log() -> list[tuple[object, bool]]:
    return []


@pytest.fixture
def poster(tg: FakeTelegram, clock: FakeClock, store: PostStore,
           hearted_log: list[tuple[object, bool]]) -> Poster:
    return Poster(
        tg.client, TOKEN, clock.sleep, clock, store, download=tg.download,
        on_hearted=lambda key, on: hearted_log.append((key, on)),
    )
