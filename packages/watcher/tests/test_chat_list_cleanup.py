"""The chat list (`/chats`, Menu [Chats]) is cleaned up like the Menu: one current list, retired by
the next list, a new Menu message or a Menu screen edited in place; the buttons on an entry edit
that entry and keep the list."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from tgpost.testing import FakeTelegram, TgRequest

from watcher.adminchat import encode_callback
from watcher.menu import menu_button
from watcher.testing import wait_until

from .test_admin import by_method
from .test_chats import CH, CH2, FULL
from .test_orchestrator import ADMIN, Running


@pytest.fixture
def tg() -> FakeTelegram:
    fake = FakeTelegram()
    fake.add_channel(CH, None, title="News")
    fake.add_channel(CH2, None, title="Deals")
    return fake


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "state.db"


def sent(tg: FakeTelegram) -> list[TgRequest]:
    return by_method(tg, "sendMessage")


def deleted(tg: FakeTelegram) -> list[int]:
    return [r.json["message_id"] for r in by_method(tg, "deleteMessage") if r.json]


def ids(reqs: list[TgRequest]) -> list[int]:
    return [r.result_id for r in reqs if r.result_id is not None]


def reported(tg: FakeTelegram) -> list[TgRequest]:
    """The two reports of the Known chats (sent when the bot was added)."""
    tg.my_chat_member(CH, "administrator", **FULL)
    tg.my_chat_member(CH2, "administrator", **FULL)
    wait_until(lambda: len(sent(tg)) == 2)
    return sent(tg)[:2]


def test_a_second_chats_deletes_the_first_list(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        reported(tg)
        tg.message(ADMIN, "/chats")
        wait_until(lambda: len(sent(tg)) == 4)
        first = ids(sent(tg)[2:4])
        tg.message(ADMIN, "/chats")
        wait_until(lambda: len(sent(tg)) == 6)
        wait_until(lambda: set(first) <= set(deleted(tg)))
    assert not set(ids(sent(tg)[4:6])) & set(deleted(tg))
    assert not set(ids(sent(tg)[:2])) & set(deleted(tg))  # the reports are left alone


def test_a_menu_message_after_chats_deletes_the_list(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        reported(tg)
        tg.message(ADMIN, "/chats")
        wait_until(lambda: len(sent(tg)) == 4)
        tg.message(ADMIN, "/menu")
        wait_until(lambda: set(ids(sent(tg)[2:4])) <= set(deleted(tg)))


def test_pressing_a_button_on_an_entry_keeps_the_list(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        reported(tg)
        tg.message(ADMIN, "/chats")
        wait_until(lambda: len(sent(tg)) == 4)
        entry = sent(tg)[2].result_id
        tg.press(ADMIN, encode_callback("chatset", str(CH)), message_id=entry or 0)
        wait_until(lambda: bool(by_method(tg, "editMessageText")))
        tg.press(ADMIN, encode_callback("chatset", str(CH2)), query_id="q2",
                 message_id=entry or 0)
        wait_until(lambda: len(by_method(tg, "editMessageText")) >= 2)
    assert not set(ids(sent(tg)[2:4])) & set(deleted(tg))


def test_chats_from_the_menu_keeps_home_and_navigating_retires_the_list(
        tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        reported(tg)
        tg.message(ADMIN, "/menu")
        wait_until(lambda: len(sent(tg)) == 3)
        home = sent(tg)[2].result_id or 0
        tg.press(ADMIN, menu_button("chats"), message_id=home)
        wait_until(lambda: len(sent(tg)) == 5)
        listed = ids(sent(tg)[3:5])
        assert home not in deleted(tg) and not set(listed) & set(deleted(tg))
        tg.press(ADMIN, menu_button("settings"), query_id="q2", message_id=home)
        wait_until(lambda: set(listed) <= set(deleted(tg)))
    assert home not in deleted(tg)


def test_a_list_message_telegram_will_not_delete_loses_its_keyboard(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        reported(tg)
        tg.message(ADMIN, "/chats")
        wait_until(lambda: len(sent(tg)) == 4)
        tg.tg_script = lambda r, n: (
            httpx.Response(400, json={"ok": False, "description": "message can't be deleted"})
            if r.method == "deleteMessage" else None)
        tg.message(ADMIN, "/menu")
        wait_until(lambda: len(by_method(tg, "editMessageReplyMarkup")) == 2)
    stripped = {r.json["message_id"] for r in by_method(tg, "editMessageReplyMarkup") if r.json}
    assert stripped == set(ids(sent(tg)[2:4]))
