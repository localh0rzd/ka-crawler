from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def fixture_text() -> Callable[[str], str]:
    """Read a page saved from the live site (tests/fixtures)."""
    return lambda name: (FIXTURES / name).read_text(encoding="utf-8")


import sqlite3
from collections.abc import Iterator

from tgpost import Poster, PostStore
from tgpost.testing import TOKEN, FakeClock, FakeTelegram

from md_crawler.testing import FakeMydealz


@pytest.fixture
def site() -> FakeMydealz:
    return FakeMydealz()


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(":memory:")
    yield conn
    conn.close()


@pytest.fixture
def poster(tg: FakeTelegram, db: sqlite3.Connection) -> Poster:
    clock = FakeClock()
    tg.clock = clock
    return Poster(tg.client, TOKEN, clock.sleep, clock, PostStore(db), download=tg.download,
                  on_hearted=lambda key, on: None)
