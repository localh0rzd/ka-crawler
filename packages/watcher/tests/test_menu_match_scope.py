"""Where each matcher of the Match rule looks (`match.in`): a cycling button per matcher on the
Match screen (either -> title -> description -> both -> either), stored under `match.in`, the
default removing the key and the emptied block; non-default scopes show on the card."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from tgpost.testing import FakeTelegram

from watcher.watchstore import WatchStore

from .test_admin import by_method
from .test_menu import KA, MD, data_of, edits, labels
from .test_menu_terms import open_card, press_button, running, stored
from .test_orchestrator import ADMIN
from watcher.testing import wait_until

SCOPED = {**KA, "searches": [
    {**KA["searches"][0], "match": {"any": ["carbon"], "in": {"any": "title"}}},
    *KA["searches"][1:]]}


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    return path


def match_screen(tg: FakeTelegram, source: str, name: str) -> Any:
    return press_button(tg, open_card(tg, source, name), "Match ▸")


def test_the_match_screen_has_a_scope_button_per_matcher_defaulting_to_either(
    tg: FakeTelegram, db: Path
):
    with running(tg, db):
        screen = match_screen(tg, "kleinanzeigen", "Rennrad")
    assert {"All in: either", "Any in: either", "None in: either", "Regex in: either"} <= set(
        labels(screen))
    assert not any(" in: " in line for line in screen.text.splitlines())  # nothing set, nothing shown
    for label in labels(screen):
        assert len(data_of(screen, label).encode()) <= 64


def test_a_press_cycles_the_scope_saves_it_and_stays_on_the_match_screen(
    tg: FakeTelegram, db: Path
):
    with running(tg, db):
        screen = match_screen(tg, "kleinanzeigen", "Rennrad")
        title = press_button(tg, screen, "All in: either")
        assert "All in: title" in labels(title) and title.text.startswith("All in (title) changed.")
        assert "Match for Kleinanzeigen Watch 'Rennrad'" in title.text
        assert stored(db, "kleinanzeigen", "Rennrad")["match"]["in"] == {"all": "title"}
        description = press_button(tg, title, "All in: title")
        both = press_button(tg, description, "All in: description")
        assert "All in: both" in labels(both)
        assert stored(db, "kleinanzeigen", "Rennrad")["match"]["in"] == {"all": "both"}
        back = press_button(tg, both, "All in: both")
    assert "All in: either" in labels(back)
    match = stored(db, "kleinanzeigen", "Rennrad")["match"]
    assert "in" not in match and match["any"] == ["carbon", "alu"] and match["price"] == {"max": 500}
    assert "Any in: description" not in description.text  # only the set matcher is listed
    assert "All in: description" in description.text.splitlines()


def test_scopes_of_different_matchers_are_kept_apart(tg: FakeTelegram, db: Path):
    with running(tg, db):
        screen = match_screen(tg, "kleinanzeigen", "Rennrad")
        screen = press_button(tg, screen, "None in: either")
        screen = press_button(tg, screen, "Regex in: either")
        screen = press_button(tg, screen, "Regex in: title")
    assert stored(db, "kleinanzeigen", "Rennrad")["match"]["in"] == {
        "none": "title", "regex": "description"}


def test_a_watch_without_a_match_block_gets_one_and_loses_it_again(tg: FakeTelegram, db: Path):
    with running(tg, db):
        screen = match_screen(tg, "kleinanzeigen", "bare")
        for _ in range(4):
            label = next(label for label in labels(screen) if label.startswith("Any in:"))
            screen = press_button(tg, screen, label)
            if _ == 0:
                assert stored(db, "kleinanzeigen", "bare")["match"] == {"in": {"any": "title"}}
    assert "match" not in stored(db, "kleinanzeigen", "bare")


def test_mydealz_watches_have_the_scope_buttons_too(tg: FakeTelegram, db: Path):
    with running(tg, db):
        screen = match_screen(tg, "mydealz", "Kaffee")
        screen = press_button(tg, screen, "All in: either")
    assert stored(db, "mydealz", "Kaffee")["match"] == {"all": ["bohnen"], "in": {"all": "title"}}
    assert "All in: title" in labels(screen)


def test_the_card_shows_a_scope_only_when_it_is_set(tg: FakeTelegram, db: Path):
    with running(tg, db):
        plain = open_card(tg, "kleinanzeigen", "Rennrad")
        assert " in:" not in plain.text
        assert not any(label.startswith("All in") for label in labels(plain))
        screen = press_button(tg, plain, "Match ▸")
        screen = press_button(tg, screen, "Any in: either")
        card = press_button(tg, screen, "⬅ Back")
    assert "Any in: title" in card.text.splitlines()
    assert "All in: " not in card.text
    assert "Any in: title" in screen.text.splitlines()


def test_the_scopes_round_trip_through_export_and_import(tg: FakeTelegram, tmp_path: Path):
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": SCOPED})
    with running(tg, path):
        tg.message(ADMIN, "/export")
        wait_until(lambda: bool(by_method(tg, "sendDocument")))
    [doc] = by_method(tg, "sendDocument")
    exported = yaml.safe_load(doc.files["document"])
    assert exported["kleinanzeigen"]["searches"][0]["match"]["in"] == {"any": "title"}
    elsewhere = tmp_path / "elsewhere.db"
    with WatchStore(elsewhere) as fresh:
        fresh.import_sections(exported)
        assert fresh.enabled_sections() == exported
        assert next(w for w in fresh.watches("kleinanzeigen") if w["name"] == "Rennrad")[
            "match"]["in"] == {"any": "title"}


def test_a_bad_scope_in_an_import_is_refused_naming_the_key(tmp_path: Path):
    from watchconfig import ConfigError

    from watcher.settings import Settings, load_sources

    path = tmp_path / "state.db"
    bad = {"searches": [{"name": "x", "term": "t",
                         "match": {"in": {"all": "body"}}}]}
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": bad})
    with pytest.raises(ConfigError, match=r"match\.in\.all: expected one of title, description"):
        load_sources(Settings("1:T", default_chat_id=1), path)
