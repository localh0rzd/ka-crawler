"""Startup validation of the Telegram setup, observed through `cli.main`."""

from __future__ import annotations

import logging
import os
import signal
import threading
from pathlib import Path

import httpx
import pytest

from watcher.cli import main

from .conftest import ADMIN, TOKEN, TgRequest, World, fixture_text

CHANNEL = -1001
GROUP = -1002


def write_config(tmp_path: Path, chat: int | str = 1, admin: int | str | None = None) -> Path:
    p = tmp_path / "c.yaml"
    admin_line = f", admin_chat_id: {admin}" if admin is not None else ""
    p.write_text(
        f"telegram: {{default_chat_id: {chat}{admin_line}}}\nkleinanzeigen:\n  searches:\n"
        "    - name: x\n      term: rennrad\n      location: Leipzig\n      radius_km: 10\n"
    )
    return p


class Run:
    def __init__(self, tmp_path: Path, w: World, capsys: pytest.CaptureFixture[str]) -> None:
        self.tmp_path, self.w, self.capsys = tmp_path, w, capsys
        self.db = tmp_path / "x.db"

    def start(self, chat: int | str = 1, admin: int | str | None = None) -> str:
        """Run `main`; returns stderr. The run is stopped by SIGTERM if the checks pass."""
        previous = signal.getsignal(signal.SIGTERM)
        timer = threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGTERM))
        timer.start()
        try:
            self.rc = main(["-c", str(write_config(self.tmp_path, chat, admin)),
                            "--db", str(self.db)], transport=self.w.client._transport)
        finally:
            timer.cancel()
            signal.signal(signal.SIGTERM, previous)
        out = self.capsys.readouterr()
        self.err = out.err
        return out.err

    def assert_refused(self, *needles: str) -> str:
        err = self.err
        assert self.rc == 2
        assert err.startswith("startup error: ")
        for needle in needles:
            assert needle in err
        assert "Traceback" not in err and "TESTTOKEN" not in err
        assert self.w.ka_requests == []
        assert not self.db.exists()
        assert self.w.sent == []
        return err


@pytest.fixture
def run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> Run:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setattr("time.sleep", lambda s: None)
    w = World()
    w.reject_other_tokens = True
    w.search_override = fixture_text("search_empty.html")
    return Run(tmp_path, w, capsys)


def test_valid_setup_continues_and_sends_no_message(
    run: Run, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    run.start(chat=1)  # a private chat, healthy defaults
    assert run.rc == 0
    methods = [q.method for q in run.w.queries]
    assert methods[:4] == ["getMe", "getWebhookInfo", "getChat", "sendChatAction"]
    assert run.w.sent == []
    assert run.w.ka_requests  # the crawler went on
    assert "bot @ka_test_bot, 1 chat(s)" in caplog.text and TOKEN not in caplog.text


def test_rejected_token(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "999:WRONGSECRET")
    run.start()
    err = run.assert_refused("TELEGRAM_BOT_TOKEN", "rejected the bot token")
    assert "WRONGSECRET" not in err
    assert [q.method for q in run.w.queries] == []  # nothing else was asked


def test_token_with_control_character(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:SECRETPART\nmore")
    run.start()
    err = run.assert_refused("TELEGRAM_BOT_TOKEN")
    assert "SECRETPART" not in err and run.w.tg_calls == 0


def test_telegram_unreachable(run: Run) -> None:
    def script(req: TgRequest, n: int) -> httpx.Response:
        raise httpx.ConnectError("no route to api.telegram.org")

    run.w.tg_script = script
    run.start()
    err = run.assert_refused("cannot reach Telegram")
    assert "token" not in err


def test_telegram_server_errors_count_as_unreachable(run: Run) -> None:
    run.w.tg_script = lambda req, n: httpx.Response(502, text="bad gateway")
    run.start()
    run.assert_refused("cannot reach Telegram")


def test_network_failure_midway_is_not_blamed_on_a_chat(run: Run) -> None:
    def script(req: TgRequest, n: int) -> httpx.Response | None:
        if req.method == "getChat":
            raise httpx.ReadTimeout("slow")
        return None

    run.w.tg_script = script
    run.start()
    err = run.assert_refused("cannot reach Telegram")
    assert "chat 1" not in err


def test_webhook_is_refused_without_printing_its_url(run: Run) -> None:
    run.w.webhook_url = "https://example.org/hook-secret"
    run.start()
    err = run.assert_refused("webhook", "deleteWebhook")
    assert "hook-secret" not in err
    assert "getChat" not in [q.method for q in run.w.queries]


def test_unknown_chat_names_chat_and_key(run: Run) -> None:
    run.w.chat_errors[1] = (400, "Bad Request: chat not found")
    run.start()
    run.assert_refused("chat 1", "default_chat_id", "chat_id of search 'x'",
                       "chat not found", "Is the bot a member of it (for a channel: an admin)?")


def test_bad_admin_chat(run: Run) -> None:
    run.w.chat_errors[ADMIN] = (403, "Forbidden: bot was kicked")
    run.start(admin=ADMIN)
    err = run.assert_refused(f"chat {ADMIN}", "admin_chat_id")
    assert "chat 1 " not in err


def test_blocked_private_chat(run: Run) -> None:
    run.w.action_errors[1] = (403, "Forbidden: bot was blocked by the user")
    run.start()
    run.assert_refused("chat 1", "press Start", "blocked by the user")


def test_channel_without_post_right(run: Run) -> None:
    run.w.add_channel(CHANNEL, GROUP)
    run.w.members[CHANNEL] = {"status": "administrator", "can_post_messages": False}
    run.start(chat=CHANNEL)
    run.assert_refused(f"chat {CHANNEL}", "Post messages")


def test_channel_where_bot_is_only_a_member(run: Run) -> None:
    run.w.add_channel(CHANNEL, GROUP)
    run.w.members[CHANNEL] = {"status": "member"}
    run.start(chat=CHANNEL)
    run.assert_refused(f"chat {CHANNEL}", "administrator")


def test_channel_creator_is_fine(run: Run) -> None:
    run.w.add_channel(CHANNEL, GROUP)
    run.w.members[CHANNEL] = {"status": "creator"}
    run.start(chat=CHANNEL)
    assert run.rc == 0


@pytest.mark.parametrize("member", [
    {"status": "left"},
    {"status": "kicked"},
    {"status": "restricted", "is_member": True, "can_send_messages": False},
    {"status": "restricted", "is_member": False, "can_send_messages": True},
])
def test_group_without_sending_rights(run: Run, member: dict[str, object]) -> None:
    run.w.chats[GROUP] = {"id": GROUP, "type": "supergroup"}
    run.w.members[GROUP] = member
    run.start(chat=GROUP)
    run.assert_refused(f"chat {GROUP}")


def test_group_where_members_may_not_send(run: Run) -> None:
    run.w.chats[GROUP] = {
        "id": GROUP, "type": "supergroup", "permissions": {"can_send_messages": False},
    }
    run.w.members[GROUP] = {"status": "member"}
    run.start(chat=GROUP)
    run.assert_refused(f"chat {GROUP}", "may not send")


def test_group_member_and_admin_are_fine(run: Run) -> None:
    run.w.chats[GROUP] = {
        "id": GROUP, "type": "group", "permissions": {"can_send_messages": True},
    }
    run.w.members[GROUP] = {"status": "member"}
    run.start(chat=GROUP)
    assert run.rc == 0


def test_discussion_group_missing(run: Run) -> None:
    run.w.add_channel(CHANNEL, GROUP)
    run.w.chat_errors[GROUP] = (400, "Bad Request: chat not found")
    run.start(chat=CHANNEL)
    run.assert_refused(str(CHANNEL), str(GROUP), "discussion group", "administrator")


def test_discussion_group_bot_not_a_member(run: Run) -> None:
    run.w.add_channel(CHANNEL, GROUP)
    run.w.members[GROUP] = {"status": "left"}
    run.start(chat=CHANNEL)
    run.assert_refused(str(CHANNEL), str(GROUP), "discussion group", "as an administrator")


def test_discussion_group_non_admin_with_privacy_mode_cannot_see_posts(run: Run) -> None:
    run.w.add_channel(CHANNEL, GROUP)
    run.w.members[GROUP] = {"status": "member"}
    run.start(chat=CHANNEL)
    run.assert_refused(str(CHANNEL), str(GROUP), "privacy mode", "as an administrator")


def test_discussion_group_non_admin_is_fine_when_bot_reads_all_messages(run: Run) -> None:
    run.w.add_channel(CHANNEL, GROUP)
    run.w.members[GROUP] = {"status": "member"}
    run.w.can_read_all_group_messages = True
    run.start(chat=CHANNEL)
    assert run.rc == 0


def test_channel_used_only_as_admin_chat_needs_no_discussion_group(run: Run) -> None:
    run.w.add_channel(CHANNEL, GROUP)
    run.w.members[GROUP] = {"status": "left"}
    run.start(chat=1, admin=CHANNEL)
    assert run.rc == 0
    assert GROUP not in [q.chat_id for q in run.w.queries if q.method == "getChat"]


def test_all_chat_problems_are_reported_together(run: Run) -> None:
    run.w.chat_errors[1] = (400, "Bad Request: chat not found")
    run.w.add_channel(CHANNEL, GROUP)
    run.w.members[CHANNEL] = {"status": "member"}
    run.start(chat=1, admin=CHANNEL)
    err = run.assert_refused("chat 1 ", f"chat {CHANNEL}")
    lines = [ln for ln in err.splitlines() if ln.lstrip().startswith("- chat")]
    assert len(lines) == 2


def once(run: Run) -> int:
    return main(["--once", "-c", str(write_config(run.tmp_path)), "--db", str(run.db)],
                transport=run.w.client._transport)


def test_once_with_valid_token_checks_telegram_and_sends_nothing(
    run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    assert once(run) == 0
    assert [q.method for q in run.w.queries][:2] == ["getMe", "getWebhookInfo"]
    assert run.w.sent == [] and not run.db.exists()
    assert run.w.ka_requests  # the dry run went on


def test_once_with_bad_token_exits_2_before_any_kleinanzeigen_request(
    run: Run, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "999:WRONGSECRET")
    assert once(run) == 2
    err = capsys.readouterr().err
    assert "startup error" in err and "WRONGSECRET" not in err
    assert run.w.ka_requests == [] and not run.db.exists()


def test_once_with_bad_chat_exits_2_before_any_kleinanzeigen_request(
    run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    run.w.chat_errors[1] = (400, "Bad Request: chat not found")
    assert once(run) == 2
    err = capsys.readouterr().err
    assert "startup error" in err and "chat 1" in err and TOKEN not in err
    assert run.w.ka_requests == [] and run.w.sent == []


def test_once_without_token_warns_and_makes_no_telegram_calls(
    run: Run, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    assert once(run) == 0
    assert "Telegram setup not checked" in caplog.text
    assert run.w.tg_calls == 0 and run.w.ka_requests and not run.db.exists()
