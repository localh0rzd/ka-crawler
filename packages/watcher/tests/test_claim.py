"""Claiming the Admin chat with a Setup code (ADR 0003): a fresh install has no Admin chat, the
start logs a code, `/claim <code>` in a private chat or group makes that chat the Admin chat."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest
import httpx
from tgpost.testing import FakeTelegram, TgRequest

from watcher.setupcode import CODE_TTL, MAX_CODES_PER_HOUR, SetupCodes
from watcher.source import Change
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import MD, texts
from .test_orchestrator import ADMIN, Running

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


def settle(tg: FakeTelegram, timeout: float = 10.0) -> None:
    """Every update queued so far has been read (and so handled: one thread does both)."""
    wait_until(lambda: not tg._updates, timeout)
    # a later update that asks for nothing; once it is read, the earlier ones are done
    tg.message(999999, "ping", chat_type="channel")
    wait_until(lambda: not tg._updates, timeout)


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
        tg.message(555, f"/claim {code}")  # used up
        tg.message(NEW, "/help")
        wait_until(lambda: len(texts(tg, NEW)) == 2)
        settle(tg)
    assert texts(tg, 555) == []
    assert admin_in_db(db) == NEW


def test_a_wrong_code_gets_no_reply_and_changes_nothing(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)
    with Running([], tg, db, admin=None):
        code = logged_code(caplog)
        tg.message(NEW, "/claim ZZZZ-ZZZZ")
        tg.message(NEW, "/claim")  # no code: an ordinary message, it asks for access (below)
        settle(tg)
        assert len(texts(tg, NEW)) == 1  # the one neutral reply, nothing for the wrong code
        assert admin_in_db(db) is None
        tg.message(NEW, f"/claim {code}")  # the right one still works: a wrong try burns nothing
        wait_until(lambda: len(texts(tg, NEW)) == 2)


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
    assert not any("Setup: send" in r.getMessage() for r in caplog.records)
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


def test_a_requested_code_is_bound_to_its_chat():
    codes = SetupCodes(clock=lambda: 0.0)
    code = codes.issue_for(NEW)
    assert code is not None
    assert codes.redeem(code, GROUP) is False  # not there ...
    assert codes.redeem(code, NEW) is True  # ... and the wrong try did not burn it
    assert codes.redeem(code, NEW) is False


def test_a_chat_gets_one_code_per_hour():
    now = [0.0]
    codes = SetupCodes(clock=lambda: now[0])
    assert codes.issue_for(NEW) is not None
    now[0] = CODE_TTL - 1
    assert codes.issue_for(NEW) is None
    assert codes.issue_for(GROUP) is not None  # another chat is not affected
    now[0] = CODE_TTL + 1
    assert codes.issue_for(NEW) is not None


def test_at_most_ten_codes_per_hour_overall():
    now = [0.0]
    codes = SetupCodes(clock=lambda: now[0])
    assert all(codes.issue_for(100 + i) is not None for i in range(MAX_CODES_PER_HOUR))
    assert codes.issue_for(500) is None
    now[0] = CODE_TTL + 1
    assert codes.issue_for(500) is not None


def test_the_startup_code_works_in_any_chat_and_does_not_count_against_the_limits():
    codes = SetupCodes(clock=lambda: 0.0)
    startup = codes.issue()
    assert all(codes.issue_for(100 + i) is not None for i in range(MAX_CODES_PER_HOUR))
    assert codes.redeem(startup, GROUP) is True


# ---- a code requested from a new chat -------------------------------------------------------


def requested_code(caplog: pytest.LogCaptureFixture, chat: int, name: str) -> str:
    def lines() -> list[str]:
        return [r.getMessage() for r in caplog.records
                if r.getMessage().startswith(f'Setup: chat "{name}" (id {chat})')]

    wait_until(lambda: bool(lines()))
    [line] = lines()
    match = re.fullmatch(
        r'Setup: chat ".*" \(id -?\d+\) asked for access\. Send /claim (\S+) there to make it '
        r"the Admin chat\.", line)
    assert match, line
    return match.group(1)


def test_any_message_from_a_new_chat_logs_a_code_and_gets_one_neutral_reply(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)
    with Running([], tg, db):
        tg.message(NEW, "/start", first_name="Alice")
        code = requested_code(caplog, NEW, "Alice")
        wait_until(lambda: bool(texts(tg, NEW)))
        tg.message(NEW, "hello again")
        tg.message(NEW, "/list")
        settle(tg)
        assert texts(tg, NEW) == [
            "If you run this bot, the setup code is in its log. Send /claim <code> here."]
        assert code not in texts(tg, NEW)[0]  # the code is only ever in the log
        [record] = [r for r in caplog.records if r.getMessage().startswith("Setup: chat")]
        assert record.levelno == logging.WARNING
        assert admin_in_db(db) is None  # still the one passed in


def test_a_group_is_named_by_its_title(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)
    with Running([], tg, db):
        tg.message(GROUP, "/start", title="Family")
        requested_code(caplog, GROUP, "Family")


def test_a_requested_code_claims_only_in_its_own_chat(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)
    with Running([], tg, db):
        tg.message(NEW, "hi", first_name="Alice")
        code = requested_code(caplog, NEW, "Alice")
        tg.message(GROUP, f"/claim@ka_test_bot {code}")
        settle(tg)
        assert admin_in_db(db) is None  # still the one passed in
        tg.message(NEW, f"/claim {code}")
        wait_until(lambda: admin_in_db(db) == NEW)
        tg.message(NEW, f"/claim {code}")  # single use
        settle(tg)


def test_a_requested_code_expires_after_an_hour(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)
    now = [1000.0]
    with Running([], tg, db, clock=lambda: now[0]):
        tg.message(NEW, "hi", first_name="Alice")
        code = requested_code(caplog, NEW, "Alice")
        settle(tg)
        now[0] += CODE_TTL + 1
        tg.message(NEW, f"/claim {code}")
        settle(tg)
        assert admin_in_db(db) is None  # still the one passed in
        tg.message(NEW, "hi again")  # an hour later a new code is allowed
        wait_until(lambda: len(texts(tg, NEW)) == 2)


def test_a_chat_asks_for_one_code_per_hour_then_only_a_debug_log(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.DEBUG)
    with Running([], tg, db):
        tg.message(NEW, "one", first_name="Alice")
        wait_until(lambda: bool(texts(tg, NEW)))
        tg.message(NEW, "two", first_name="Alice")
        settle(tg)
    assert len(texts(tg, NEW)) == 1
    assert len([r for r in caplog.records if r.getMessage().startswith("Setup: chat")]) == 1
    limited = [r for r in caplog.records if "rate limit" in r.getMessage()]
    assert limited and all(r.levelno == logging.DEBUG for r in limited)


def test_ten_codes_per_hour_overall(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.DEBUG)
    with Running([], tg, db):
        for i in range(MAX_CODES_PER_HOUR + 3):
            tg.message(100 + i, "hi", first_name=f"User{i}")
        settle(tg, timeout=60)  # the Poster paces its sends
        assert sum(len(texts(tg, 100 + i)) for i in range(MAX_CODES_PER_HOUR + 3)) == (
            MAX_CODES_PER_HOUR)
    setups = [r for r in caplog.records if r.getMessage().startswith("Setup: chat")]
    assert len(setups) == MAX_CODES_PER_HOUR
    assert all(r.levelno == logging.WARNING for r in setups)
    assert any("rate limit" in r.getMessage() and r.levelno == logging.DEBUG
               for r in caplog.records)


def test_ordinary_group_messages_request_nothing_but_a_command_does(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO)
    with Running([], tg, db):
        for i in range(MAX_CODES_PER_HOUR + 2):  # more groups than the hourly budget
            tg.message(-5000 - i, "nice post, thanks", title=f"Chat {i}")
        tg.message(GROUP, "see /start", title="Family")  # a command is the first word only
        settle(tg, timeout=60)
        assert not any(texts(tg, -5000 - i) for i in range(MAX_CODES_PER_HOUR + 2))
        assert texts(tg, GROUP) == []
        assert not any(r.levelno >= logging.INFO and r.name.startswith("watcher")
                       and "Setup" in r.getMessage() for r in caplog.records)
        tg.message(GROUP, "/start@ka_test_bot", title="Family")  # budget is untouched
        code = requested_code(caplog, GROUP, "Family")
        wait_until(lambda: len(texts(tg, GROUP)) == 1)
        tg.message(GROUP, f"/claim {code}", title="Family")
        wait_until(lambda: admin_in_db(db) == GROUP)


def test_a_channel_or_unknown_update_requests_no_code(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)
    with Running([], tg, db):
        tg.message(-1001, "post", chat_type="channel")
        tg.queue_update({"channel_post": {
            "message_id": 5, "chat": {"id": -1002, "type": "channel"}, "text": "x"}})
        tg.press(NEW, "whatever")
        settle(tg)
    assert not any(r.getMessage().startswith("Setup: chat") for r in caplog.records)
    assert texts(tg, -1001) == [] and texts(tg, -1002) == [] and texts(tg, NEW) == []


# ---- the claim moves the Admin chat ---------------------------------------------------------


def test_a_claim_moves_the_admin_chat_and_the_old_one_is_told_and_then_ignored(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)
    with Running([], tg, db):
        tg.message(GROUP, "/start", title="Family")
        code = requested_code(caplog, GROUP, "Family")
        wait_until(lambda: bool(texts(tg, GROUP)))
        tg.message(GROUP, f"/claim@ka_test_bot {code}", title="Family")
        wait_until(lambda: len(texts(tg, GROUP)) == 2)
        assert admin_in_db(db) == GROUP
        assert texts(tg, ADMIN) == ["The Admin chat moved to Family."]
        [welcome] = texts(tg, GROUP)[1:]
        assert "Admin chat" in welcome
        before = len(texts(tg, ADMIN))
        tg.message(ADMIN, "/list")  # the old Admin chat is a stranger now
        tg.message(GROUP, "/help")
        wait_until(lambda: len(texts(tg, GROUP)) == 3)
        settle(tg)
        assert len(texts(tg, ADMIN)) == before + 1  # only the neutral reply, no command answer
        assert "setup code is in its log" in texts(tg, ADMIN)[-1]


def test_a_failing_notification_does_not_undo_the_move(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)

    def script(req: TgRequest, n: int) -> httpx.Response | None:
        if req.method == "sendMessage" and req.json and req.json["chat_id"] == ADMIN:
            return httpx.Response(403, json={"ok": False, "description": "bot was blocked"})
        return None

    tg.tg_script = script
    with Running([], tg, db):
        tg.message(NEW, "hi", first_name="Alice")
        code = requested_code(caplog, NEW, "Alice")
        tg.message(NEW, f"/claim {code}")
        wait_until(lambda: admin_in_db(db) == NEW)
        wait_until(lambda: len(texts(tg, NEW)) == 2)  # the welcome still went out
        tg.message(NEW, "/help")
        wait_until(lambda: len(texts(tg, NEW)) == 3)
    assert admin_in_db(db) == NEW


def test_a_move_reloads_running_sources(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)
    with WatchStore(db) as store:
        store.import_sections({"mydealz": MD})
    src = FakeSource("mydealz")
    with Running([src], tg, db):
        tg.message(NEW, "hi", first_name="Alice")
        code = requested_code(caplog, NEW, "Alice")
        wait_until(lambda: src.polls >= 1)
        tg.message(NEW, f"/claim {code}")
        wait_until(lambda: len(src.applied) >= 1)
