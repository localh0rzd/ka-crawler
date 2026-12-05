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
def db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    """The Telegram side of the state file `tmp_path / "state.db"`, which the `store` fixtures
    of the tests open too (a recheck reads the Message map through the Source's own store)."""
    conn = sqlite3.connect(tmp_path / "state.db")
    yield conn
    conn.close()


@pytest.fixture
def poster(tg: FakeTelegram, db: sqlite3.Connection) -> Poster:
    clock = FakeClock()
    tg.clock = clock
    return Poster(tg.client, TOKEN, clock.sleep, clock, PostStore(db), download=tg.download,
                  on_hearted=lambda key, on: None)
