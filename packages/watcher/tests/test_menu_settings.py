"""The Settings screen of the Menu (spec decision 14): Source buttons, a card of the settings with
value or default, reply prompts with [Clear], saved and applied as `/settings` does."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tgpost.testing import FakeTelegram, TgRequest

from watcher.menu import menu_button
from watcher.sources import source_title
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import by_method
from .test_live import Sources
from .test_menu import KA, MD, data_of, edits, labels
from .test_menu_prompts import deleted, prompt_id, sent
from .test_orchestrator import ADMIN, Running

CARD_ID = 8000


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    return path


def settings_of(db: Path, source: str = "mydealz") -> dict[str, Any]:
    with WatchStore(db) as store:
        return {k: v for k, v in store.all_sections()[source].items()
                if k not in ("watches", "searches")}


def open_source_card(tg: FakeTelegram, source: str = "mydealz") -> TgRequest:
    """Home's [Settings], then the Source's button: the settings card (an edit of message 8000)."""
    tg.press(ADMIN, menu_button("settings"), query_id="a", message_id=CARD_ID)
    wait_until(lambda: len(edits(tg)) == 1)
    tg.press(ADMIN, data_of(edits(tg)[0], source_title(source)), query_id="b", message_id=CARD_ID)
    wait_until(lambda: len(edits(tg)) == 2)
    return edits(tg)[1]


def press_setting(tg: FakeTelegram, card: TgRequest, label: str) -> TgRequest:
    tg.press(ADMIN, data_of(card, label), query_id="c", message_id=CARD_ID)
    wait_until(lambda: bool(sent(tg)))
    return sent(tg)[-1]


def test_settings_lists_the_sources_with_settings_and_the_card_shows_values_and_defaults(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db, source_builder=Sources()):
        card = open_source_card(tg)
    assert labels(edits(tg)[0]) == ["Kleinanzeigen", "mydealz", "Hearted chat", "⬅ Back", "🏠 Menu"]
    assert "interval: 90 s" in card.text
    assert "recheck_interval: — (default 3600 s)" in card.text
    assert "expired_watch_days: — (default 30 days)" in card.text
    assert {"interval", "recheck_interval", "expired_watch_days", "⬅ Back"} <= set(labels(card))


def test_the_kleinanzeigen_card_shows_defaults_and_a_page_count_is_stored_as_an_int(
    tg: FakeTelegram, db: Path
):
    src = FakeSource("kleinanzeigen")
    sources = Sources()
    sources.made["kleinanzeigen"] = src
    with Running([src], tg, db, source_builder=sources):  # type: ignore[list-item]
        wait_until(lambda: src.polls >= 1)
        card = open_source_card(tg, "kleinanzeigen")
        assert "interval: — (default 300 s)" in card.text
        assert "max_pages: — (default 5 pages)" in card.text
        assert "seed_pages: — (default 3 pages)" in card.text
        assert "backoff_max: — (default 21600 s)" in card.text
        assert "hearted_interval: — (default: as interval, 300 s)" in card.text
        prompt = press_setting(tg, card, "max_pages")
        tg.message(ADMIN, "8", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
        wait_until(lambda: bool(src.applied))
    stored = settings_of(db, "kleinanzeigen")["max_pages"]
    assert stored == 8 and isinstance(stored, int)
    assert "max_pages: 8 pages" in sent(tg)[1].text


def test_a_fractional_page_count_is_refused(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db, source_builder=Sources()):
        prompt = press_setting(tg, open_source_card(tg, "kleinanzeigen"), "max_pages")
        tg.message(ADMIN, "2,5", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
    assert "max_pages" not in settings_of(db, "kleinanzeigen")
    assert sent(tg)[1].text.startswith("Not changed:")
    assert "kleinanzeigen.max_pages" in sent(tg)[1].text


def test_the_settings_command_without_arguments_opens_the_screen(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=Sources()):
        tg.message(ADMIN, "/settings")
        wait_until(lambda: bool(sent(tg)))
    assert labels(sent(tg)[0]) == ["Kleinanzeigen", "mydealz", "Hearted chat", "⬅ Back", "🏠 Menu"]


@pytest.mark.parametrize(("label", "key", "reply", "value"), [
    ("interval", "interval", "600", 600),
    ("recheck_interval", "recheck_interval", "7200", 7200),
    ("expired_watch_days", "expired_watch_days", "2,5", 2.5),
])
def test_each_setting_is_set_by_a_reply_and_cleared_by_its_button(
    tg: FakeTelegram, db: Path, label: str, key: str, reply: str, value: float
):
    src = FakeSource("mydealz")
    sources = Sources()
    sources.made["mydealz"] = src
    with Running([src], tg, db, source_builder=sources):  # type: ignore[list-item]
        wait_until(lambda: src.polls >= 1)
        prompt = press_setting(tg, open_source_card(tg), label)
        assert f"new {label}" in prompt.text and labels(prompt) == ["Clear", "Cancel"]
        answer = tg.message(ADMIN, reply, reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
        assert settings_of(db)[key] == value
        fresh = sent(tg)[1]
        assert fresh.text.startswith(f"{label} changed; mydealz settings saved; they apply at its next cycle.")
        # the prompt, the old card and the reply are deleted after the fresh card is sent
        wait_until(lambda: set(deleted(tg)) == {prompt_id(prompt), CARD_ID, answer})
        wait_until(lambda: bool(src.applied))
        # [Clear] on a fresh prompt removes the key again
        tg.press(ADMIN, data_of(fresh, label), query_id="d", message_id=9000)
        wait_until(lambda: len(sent(tg)) == 3)
        tg.press(ADMIN, data_of(sent(tg)[2], "Clear"), query_id="e", message_id=prompt_id(sent(tg)[2]))
        wait_until(lambda: len(sent(tg)) == 4)
    assert key not in settings_of(db)
    cleared = sent(tg)[3]
    assert cleared.text.startswith(f"{label} cleared; mydealz settings saved")
    assert f"{label}: — (default" in cleared.text


def test_clearing_a_setting_that_is_not_set_changes_nothing(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=Sources()):
        prompt = press_setting(tg, open_source_card(tg), "recheck_interval")
        tg.press(ADMIN, data_of(prompt, "Clear"), query_id="e", message_id=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
    assert "recheck_interval" not in settings_of(db)
    assert sent(tg)[1].text.startswith("recheck_interval is not set; nothing changed.")


def test_a_value_below_the_minimum_is_refused_with_a_fresh_prompt(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=Sources()):
        prompt = press_setting(tg, open_source_card(tg), "interval")
        tg.message(ADMIN, "1", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
        again = sent(tg)[1]
        tg.message(ADMIN, "abc", reply_to=prompt_id(again))
        wait_until(lambda: len(sent(tg)) == 3)
    assert settings_of(db)["interval"] == 90
    assert again.text.startswith("Not changed:") and "at least 30" in again.text
    assert labels(again) == ["Clear", "Cancel"]
    assert prompt_id(prompt) in deleted(tg)
    assert sent(tg)[2].text.startswith("Not changed: 'abc' is not a number.")


def test_a_source_that_is_not_running_applies_its_settings_when_it_starts(
    tg: FakeTelegram, db: Path
):
    with WatchStore(db) as store:
        store.set_enabled("mydealz", False)
    with Running([], tg, db, source_builder=Sources()):
        prompt = press_setting(tg, open_source_card(tg), "interval")
        tg.message(ADMIN, "300", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
    assert "they apply when it starts." in sent(tg)[1].text
    assert settings_of(db)["interval"] == 300
    assert not by_method(tg, "answerCallbackQuery")[-1].json.get("text")  # no error toast


def test_hearted_interval_is_set_by_a_reply_cleared_by_its_button_and_defaults_to_interval(
    tg: FakeTelegram, db: Path
):
    src = FakeSource("kleinanzeigen")
    sources = Sources()
    sources.made["kleinanzeigen"] = src
    with Running([src], tg, db, source_builder=sources):  # type: ignore[list-item]
        wait_until(lambda: src.polls >= 1)
        prompt = press_setting(tg, open_source_card(tg, "kleinanzeigen"), "hearted_interval")
        assert "new hearted_interval" in prompt.text and labels(prompt) == ["Clear", "Cancel"]
        tg.message(ADMIN, "120", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
        assert settings_of(db, "kleinanzeigen")["hearted_interval"] == 120
        fresh = sent(tg)[1]
        assert "hearted_interval: 120 s" in fresh.text
        tg.press(ADMIN, data_of(fresh, "hearted_interval"), query_id="d", message_id=9000)
        wait_until(lambda: len(sent(tg)) == 3)
        tg.press(ADMIN, data_of(sent(tg)[2], "Clear"), query_id="e", message_id=prompt_id(sent(tg)[2]))
        wait_until(lambda: len(sent(tg)) == 4)
    assert "hearted_interval" not in settings_of(db, "kleinanzeigen")
    assert "hearted_interval: — (default: as interval, 300 s)" in sent(tg)[3].text


def test_hearted_interval_below_the_minimum_is_refused(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=Sources()):
        prompt = press_setting(tg, open_source_card(tg, "kleinanzeigen"), "hearted_interval")
        tg.message(ADMIN, "10", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
    assert "hearted_interval" not in settings_of(db, "kleinanzeigen")
    assert sent(tg)[1].text.startswith("Not changed:")
