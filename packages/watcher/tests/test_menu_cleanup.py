"""Menu cleanup (ticket 09): one live Menu message in the Admin chat, the user's menu commands
and invalid or expired replies deleted, legacy flows as in-place screens, one footer on every
screen, and an informative Home; seen through the fake Telegram and a running Orchestrator."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from tgpost.testing import FakeTelegram, TgRequest

from watcher.adminchat import EXPIRED, INVALID, watch_token
from watcher.menu import menu_button
from watcher.source import Place
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import buttons, by_method
from .test_live import Sources
from .test_menu import KA, MD, MESSAGE, edits, labels, press
from .test_orchestrator import ADMIN, Running


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    return path


def running(tg: FakeTelegram, db: Path, **kwargs: object) -> Running:
    return Running([], tg, db, source_builder=Sources(), **kwargs)  # type: ignore[arg-type]


def sent(tg: FakeTelegram) -> list[TgRequest]:
    return by_method(tg, "sendMessage")


def deleted(tg: FakeTelegram) -> list[int]:
    return [r.json["message_id"] for r in by_method(tg, "deleteMessage") if r.json]


def answers(tg: FakeTelegram) -> list[str | None]:
    return [r.json.get("text") for r in by_method(tg, "answerCallbackQuery") if r.json]


def refuse_deletes(tg: FakeTelegram) -> None:
    tg.tg_script = lambda r, n: (
        httpx.Response(400, json={"ok": False, "description": "message can't be deleted"})
        if r.method == "deleteMessage" else None)


# ---- A: one live Menu message ---------------------------------------------------------------------
def test_a_new_menu_message_deletes_the_previous_live_one(tg: FakeTelegram, db: Path):
    with running(tg, db):
        tg.message(ADMIN, "/menu")
        wait_until(lambda: len(sent(tg)) == 1)
        tg.message(ADMIN, "/list")
        wait_until(lambda: len(sent(tg)) == 2)
        wait_until(lambda: sent(tg)[0].result_id in deleted(tg))
        tg.message(ADMIN, "/settings")
        wait_until(lambda: len(sent(tg)) == 3)
        wait_until(lambda: sent(tg)[1].result_id in deleted(tg))
    assert sent(tg)[2].result_id not in deleted(tg)


def test_a_menu_message_telegram_will_not_delete_loses_its_keyboard(tg: FakeTelegram, db: Path):
    refuse_deletes(tg)
    with running(tg, db):
        tg.message(ADMIN, "/menu")
        wait_until(lambda: len(sent(tg)) == 1)
        tg.message(ADMIN, "/list")
        wait_until(lambda: bool(by_method(tg, "editMessageReplyMarkup")))
    [strip] = by_method(tg, "editMessageReplyMarkup")
    assert strip.json is not None and strip.json["message_id"] == sent(tg)[0].result_id


def test_pressing_buttons_edits_the_live_message_and_deletes_nothing(tg: FakeTelegram, db: Path):
    with running(tg, db):
        tg.message(ADMIN, "/menu")
        wait_until(lambda: len(sent(tg)) == 1)
        live = sent(tg)[0].result_id
        for n, screen in enumerate(["wl", "home"]):
            tg.press(ADMIN, menu_button(screen, *(["0"] if screen == "wl" else [])),
                     query_id=f"q{n}", message_id=live or 0)
            wait_until(lambda: len(edits(tg)) == n + 1)
    assert len(sent(tg)) == 1
    assert live not in deleted(tg)


def test_other_messages_of_the_bot_are_left_alone(tg: FakeTelegram, db: Path):
    with running(tg, db):
        tg.message(ADMIN, "/cancel")  # "Nothing is waiting for an answer."
        wait_until(lambda: len(sent(tg)) == 1)
        tg.message(ADMIN, "/menu")
        wait_until(lambda: len(sent(tg)) == 2)
    assert sent(tg)[0].result_id not in deleted(tg)


# ---- B: the commands that open the Menu are deleted -----------------------------------------------
@pytest.mark.parametrize("command", ["/menu", "/start", "/list", "/edit", "/add", "/settings",
                                     "/cancel"])
def test_the_command_that_opens_the_menu_is_deleted(tg: FakeTelegram, db: Path, command: str):
    with running(tg, db):
        mine = tg.message(ADMIN, command)
        wait_until(lambda: mine in deleted(tg))


def test_a_command_with_arguments_stays(tg: FakeTelegram, db: Path):
    with running(tg, db):
        mine = tg.message(ADMIN, "/settings notarealthing")
        wait_until(lambda: bool(sent(tg)))
    assert mine not in deleted(tg)


# ---- C: legacy flows as in-place screens ----------------------------------------------------------
def test_remove_is_confirmed_and_reported_in_place(tg: FakeTelegram, db: Path):
    token = watch_token("tv")
    with running(tg, db):
        press(tg, "rm", "mydealz", token)
        wait_until(lambda: len(edits(tg)) == 1)
        confirm = edits(tg)[0]
        assert "tv" in confirm.text
        assert labels(confirm) == ["Confirm remove", "⬅ Back", "↩ Card", "🏠 Menu"]
        press(tg, "rg", "mydealz", token, query="q2")
        wait_until(lambda: len(edits(tg)) == 2)
    result = edits(tg)[1]
    assert "Removed 'tv'" in result.text
    assert labels(result) == ["⬅ Watches", "🏠 Menu"]
    assert not sent(tg)
    with WatchStore(db) as store:
        assert [w["name"] for w in store.watches("mydealz")] == ["Kaffee"]


def test_edit_as_yaml_shows_in_place(tg: FakeTelegram, db: Path):
    with running(tg, db):
        press(tg, "ey", "mydealz", watch_token("tv"))
        wait_until(lambda: len(edits(tg)) == 1)
    shown = edits(tg)[0]
    assert shown.json is not None and shown.json["parse_mode"] == "HTML"
    assert "<pre>" in shown.text and "tv" in shown.text
    assert labels(shown)[-1] == "🏠 Menu"
    assert not sent(tg)


def test_an_invalid_button_is_answered_with_a_toast(tg: FakeTelegram, db: Path):
    with running(tg, db):
        press(tg, "nope")
        wait_until(lambda: bool(answers(tg)))
    assert answers(tg) == [INVALID]
    assert not sent(tg) and not edits(tg)


# ---- D: prompt hygiene ----------------------------------------------------------------------------
def test_an_expired_prompt_message_is_swept_at_the_next_update(tg: FakeTelegram, db: Path):
    now = [1000.0]
    with running(tg, db, clock=lambda: now[0]):
        tg.press(ADMIN, menu_button("wc", "kleinanzeigen", watch_token("bare")), message_id=MESSAGE)
        wait_until(lambda: len(edits(tg)) == 1)
        tg.press(ADMIN, dict(buttons(edits(tg)[0]))["Term"], query_id="f", message_id=MESSAGE)
        wait_until(lambda: len(sent(tg)) == 1)
        prompt = sent(tg)[0].result_id
        now[0] += 3601
        tg.message(ADMIN, "hello")
        wait_until(lambda: prompt in deleted(tg))


def test_a_reply_to_an_expired_prompt_opens_home_with_the_sentence(tg: FakeTelegram, db: Path):
    with running(tg, db):
        mine = tg.message(ADMIN, "gravel", reply_to=4242)
        wait_until(lambda: len(sent(tg)) == 1)
        wait_until(lambda: {mine, 4242} <= set(deleted(tg)))
    home = sent(tg)[0]
    assert home.text.startswith(EXPIRED)
    assert "🏠 Menu" not in labels(home)


def test_cancel_under_the_location_suggestions_returns_to_the_card_in_place(
    tg: FakeTelegram, db: Path
):
    src = FakeSource("kleinanzeigen")
    src.places = {"leipzig": [Place(4233, "Leipzig - Sachsen"), Place(5001, "Leipzig - X")]}
    with Running([src], tg, db, source_builder=Sources()):
        prompt = press_field(tg, "Rennrad", "Location")
        tg.message(ADMIN, "Leipzig", reply_to=prompt.result_id)
        wait_until(lambda: len(sent(tg)) == 2)
        suggestions = sent(tg)[1]
        before = len(edits(tg))
        tg.press(ADMIN, dict(buttons(suggestions))["Cancel"], query_id="c",
                 message_id=suggestions.result_id or 0)
        wait_until(lambda: len(edits(tg)) == before + 1)
    card = edits(tg)[-1]
    assert "Rennrad" in card.text and labels(card)[-2:] == ["⬅ Watches", "🏠 Menu"]
    assert card.json is not None and card.json["message_id"] == suggestions.result_id
    assert suggestions.result_id not in deleted(tg)


def press_field(tg: FakeTelegram, name: str, button: str) -> TgRequest:
    press(tg, "wc", "kleinanzeigen", watch_token(name))
    wait_until(lambda: len(edits(tg)) == 1)
    tg.press(ADMIN, dict(buttons(edits(tg)[0]))[button], query_id="f", message_id=MESSAGE)
    wait_until(lambda: bool(sent(tg)))
    return sent(tg)[0]


def test_cancel_on_an_ordinary_prompt_deletes_just_the_prompt(tg: FakeTelegram, db: Path):
    with running(tg, db):
        prompt = press_field(tg, "bare", "Term")
        tg.press(ADMIN, dict(buttons(prompt))["Cancel"], query_id="c",
                 message_id=prompt.result_id or 0)
        wait_until(lambda: prompt.result_id in deleted(tg))
    assert MESSAGE not in deleted(tg)


# ---- E: the footer --------------------------------------------------------------------------------
@pytest.mark.parametrize("screen, args, footer", [
    ("wl", ["0"], ["🏠 Menu"]),
    ("wc", ["mydealz", "tv"], ["⬅ Watches", "🏠 Menu"]),
    ("wm", ["mydealz", "tv"], ["⬅ Back", "🏠 Menu"]),
    ("ch", ["mydealz", "tv"], ["⬅ Back", "🏠 Menu"]),
])
def test_every_screen_below_home_ends_with_back_and_home(
    tg: FakeTelegram, db: Path, screen: str, args: list[str], footer: list[str]
):
    shown = [watch_token(a) if a == "tv" else a for a in args]
    with running(tg, db):
        press(tg, screen, *shown)
        wait_until(lambda: len(edits(tg)) == 1)
    assert labels(edits(tg)[0])[-len(footer):] == footer


def test_home_has_no_footer(tg: FakeTelegram, db: Path):
    with running(tg, db):
        press(tg, "home")
        wait_until(lambda: len(edits(tg)) == 1)
    assert "🏠 Menu" not in labels(edits(tg)[0])


def test_the_card_footer_is_watches_and_home(tg: FakeTelegram, db: Path):
    with running(tg, db):
        press(tg, "wc", "mydealz", watch_token("tv"))
        wait_until(lambda: len(edits(tg)) == 1)
    assert labels(edits(tg)[0])[-2:] == ["⬅ Watches", "🏠 Menu"]


# ---- F: informative Home --------------------------------------------------------------------------
def test_home_shows_a_line_per_source_and_the_chats(tg: FakeTelegram, db: Path):
    with running(tg, db):
        press(tg, "home")
        wait_until(lambda: len(edits(tg)) == 1)
    text = edits(tg)[0].text
    assert "Kleinanzeigen" in text and "mydealz" in text.lower()
    assert "2 Watches" in text
    assert "Hearted" in text and "not set" in text
    assert "/help lists the commands." in text
