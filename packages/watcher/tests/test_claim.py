"""Claiming the Admin chat with a Setup code (ADR 0003): a fresh install has no Admin chat, the
start logs a code, `/claim <code>` in a private chat or group makes that chat the Admin chat."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest
from tgpost.testing import FakeTelegram

from watcher.setupcode import CODE_TTL, SetupCodes
from watcher.source import Change
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import MD, texts
from .test_orchestrator import Running

NEW = 4242
GROUP = -100777


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "state.db"


def logged_code(caplog: pytest.LogCaptureFixture) -> str:
    wait_until(lambda: any("Setup: send /claim" in r.getMessage() for r in caplog.records))
    [record] = [r for r in caplog.records if "Setup: send /claim" in r.getMessage()]
    assert record.levelno == logging.WARNING
    match = re.search(r"/claim (\S+) to @ka_test_bot", record.getMessage())
    assert match, record.getMessage()
    return match.group(1)


def admin_in_db(db: Path) -> object:
    with WatchStore(db) as store:
        return store.chat_settings().get("admin_chat_id")


def settle(tg: FakeTelegram) -> None:
    """Every update queued so far has been read (and so handled: one thread does both)."""
    wait_until(lambda: not tg._updates)
    tg.message(999999, "ping")  # a later update; once it is read, the earlier ones are done
    wait_until(lambda: not tg._updates)


def test_fresh_install_claims_from_a_private_chat(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)
    with Running([], tg, db, admin=None):
        code = logged_code(caplog)
        tg.message(NEW, f"/claim {code}")
        wait_until(lambda: bool(texts(tg, NEW)))
        assert admin_in_db(db) == NEW
        [welcome] = texts(tg, NEW)
        assert "Admin chat" in welcome and "/help" in welcome and "/list" in welcome
        assert code not in welcome
        tg.message(NEW, "/help")
        wait_until(lambda: len(texts(tg, NEW)) == 2)  # commands work from the new Admin chat


def test_a_group_claims_with_the_bot_name(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)
    with Running([], tg, db, admin=None):
        code = logged_code(caplog)
        tg.message(GROUP, f"/claim@other_bot {code}")  # addressed to another bot: not ours
        tg.message(GROUP, f"/claim@ka_test_bot {code.lower()}")  # case does not matter
        wait_until(lambda: bool(texts(tg, GROUP)))
    assert admin_in_db(db) == GROUP


def test_after_a_claim_other_chats_are_ignored_as_before(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)
    with Running([], tg, db, admin=None):
        code = logged_code(caplog)
        tg.message(NEW, f"/claim {code}")
        wait_until(lambda: bool(texts(tg, NEW)))
        tg.message(555, "/help")
        tg.message(555, f"/claim {code}")
        tg.message(NEW, "/help")
        wait_until(lambda: len(texts(tg, NEW)) == 2)
    assert texts(tg, 555) == []
    assert admin_in_db(db) == NEW


def test_a_wrong_code_gets_no_reply_and_changes_nothing(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)
    with Running([], tg, db, admin=None):
        code = logged_code(caplog)
        tg.message(NEW, "/claim ZZZZ-ZZZZ")
        tg.message(NEW, "/claim")
        tg.message(NEW, "/help")
        settle(tg)
        assert texts(tg, NEW) == []
        assert admin_in_db(db) is None
        tg.message(NEW, f"/claim {code}")  # the right one still works: a wrong try burns nothing
        wait_until(lambda: bool(texts(tg, NEW)))


def test_a_code_works_once():
    codes = SetupCodes(clock=lambda: 0.0)
    code = codes.issue()
    assert codes.redeem(code, NEW) is True
    assert codes.redeem(code, NEW) is False


def test_a_channel_cannot_claim(tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.WARNING)
    with Running([], tg, db, admin=None):
        code = logged_code(caplog)
        tg.message(-1001, f"/claim {code}", chat_type="channel")
        tg.queue_update({"channel_post": {
            "message_id": 5, "chat": {"id": -1002, "type": "channel"}, "text": f"/claim {code}"}})
        settle(tg)
        assert admin_in_db(db) is None
        assert texts(tg, -1001) == [] and texts(tg, -1002) == []


def test_no_code_is_logged_when_an_admin_chat_exists(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)
    with Running([], tg, db):
        tg.message(NEW, "/claim ABCD-EFGH")
        settle(tg)
    assert not any("Setup:" in r.getMessage() for r in caplog.records)
    assert texts(tg, NEW) == []


def test_a_claim_makes_running_sources_reload_their_section(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)
    with WatchStore(db) as store:
        store.import_sections({"mydealz": MD})
    src = FakeSource("mydealz")
    with Running([src], tg, db, admin=None):
        code = logged_code(caplog)
        wait_until(lambda: src.polls >= 1)
        tg.message(NEW, f"/claim {code}")
        wait_until(lambda: len(src.applied) >= 1)  # Watches without a chat now post to it
    changes: list[Change] = src.applied[0][1]
    assert changes == []


# ---- the codes themselves -------------------------------------------------------------------


def test_codes_are_random_and_look_like_the_spec():
    codes = SetupCodes(clock=lambda: 0.0)
    a, b = codes.issue(), codes.issue()
    assert a != b
    assert re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4}", a)


def test_a_code_expires_after_an_hour():
    now = [0.0]
    codes = SetupCodes(clock=lambda: now[0])
    code = codes.issue()
    now[0] = CODE_TTL + 1
    assert codes.redeem(code, NEW) is False
    fresh = codes.issue()
    now[0] += CODE_TTL - 1
    assert codes.redeem(fresh, NEW) is True


def test_a_wrong_code_does_not_use_up_a_right_one():
    codes = SetupCodes(clock=lambda: 0.0)
    code = codes.issue()
    assert codes.redeem("ZZZZ-ZZZZ", NEW) is False
    assert codes.redeem(f" {code.lower()} ", NEW) is True
