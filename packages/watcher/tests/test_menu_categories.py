"""The Category browser of the Menu (spec decision 12): configured ids with names and [❌], a walk
down Kleinanzeigen's tree with [Include] / [Exclude], and [Add by id]."""

from __future__ import annotations

from pathlib import Path

import pytest
from tgpost.testing import FakeTelegram, TgRequest
from watchconfig import ConfigError

from watcher.source import CategoryNode, Reseed
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import by_method
from .test_menu import KA, MD, seed, edits, labels
from .test_menu_prompts import CARD_ID, deleted, sent, stored
from .test_menu_terms import open_card, press_button
from .test_orchestrator import ADMIN, Running
from .test_live import Sources

TREE = {
    185: CategoryNode(185, "Freizeit, Hobby", None),
    217: CategoryNode(217, "Fahrräder", 185),
    220: CategoryNode(220, "Rennräder", 217),
    1: CategoryNode(1, "Auto, Rad & Boot", None),
    216: CategoryNode(216, "Autos", 1),
}


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    for watch in KA["searches"]:  # they have run before: a change to what is fetched reseeds them
        seed(path, "kleinanzeigen", watch["name"])
    return path


@pytest.fixture
def src() -> FakeSource:
    source = FakeSource("kleinanzeigen")
    source.categories = dict(TREE)
    return source


def running(tg: FakeTelegram, db: Path, src: FakeSource) -> Running:
    return Running([src], tg, db, source_builder=Sources())


def categories(tg: FakeTelegram, name: str) -> TgRequest:
    return press_button(tg, open_card(tg, "kleinanzeigen", name), "Categories ▸")


def test_only_kleinanzeigen_cards_have_a_categories_button(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        shown = open_card(tg, "kleinanzeigen", "bare")
    assert "Categories ▸" in labels(shown)
    tg2 = FakeTelegram()
    with running(tg2, db, src):
        shown = open_card(tg2, "mydealz", "tv")
    assert "Categories ▸" not in labels(shown)


def test_the_screen_lists_the_ids_with_names_and_a_remove_button_each(
    tg: FakeTelegram, db: Path, src: FakeSource
):
    with running(tg, db, src):
        screen = categories(tg, "Rennrad")
    assert labels(screen) == ["❌ Include: Fahrräder (217)", "❌ Exclude: Auto, Rad & Boot (1)",
                              "Browse", "Add by id", "Clear all", "⬅ Back", "🏠 Menu"]
    assert "Include: Fahrräder (217)" in screen.text and "Exclude: Auto, Rad & Boot (1)" in screen.text


def test_browsing_down_two_levels_and_including(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        screen = press_button(tg, categories(tg, "bare"), "Browse")
        assert labels(screen) == ["Freizeit, Hobby", "Auto, Rad & Boot", "⬅ Back", "↩ Card", "🏠 Menu"]
        screen = press_button(tg, screen, "Freizeit, Hobby")
        assert labels(screen) == ["Fahrräder", "Include", "Exclude", "⬅ Back", "↩ Card", "🏠 Menu"]
        screen = press_button(tg, screen, "Fahrräder")
        assert labels(screen) == ["Rennräder", "Include", "Exclude", "⬅ Back", "↩ Card", "🏠 Menu"]
        assert "Freizeit, Hobby ▸ Fahrräder (217)" in screen.text
        done = press_button(tg, screen, "Include")
        wait_until(lambda: bool(src.applied))
    assert stored(db, "kleinanzeigen", "bare")["categories"] == {"include": [217]}
    assert "Included Fahrräder (217)." in done.text and "categories changed; seeded again" in done.text
    assert "❌ Include: Fahrräder (217)" in labels(done)
    assert src.applied[-1][1] == [Reseed("bare")]


def test_back_walks_up_the_tree_and_marks_chosen_categories(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        screen = press_button(tg, categories(tg, "Rennrad"), "Browse")
        screen = press_button(tg, screen, "Freizeit, Hobby")
        assert "✅ Fahrräder" in labels(screen)
        top = press_button(tg, screen, "⬅ Back")
        assert "🚫 Auto, Rad & Boot" in labels(top)
        assert labels(top)[0] == "Freizeit, Hobby"


def test_excluding(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        screen = press_button(tg, categories(tg, "bare"), "Browse")
        screen = press_button(tg, screen, "Auto, Rad & Boot")
        done = press_button(tg, screen, "Exclude")
    assert stored(db, "kleinanzeigen", "bare")["categories"] == {"exclude": [1]}
    assert "Excluded Auto, Rad & Boot (1)." in done.text


def test_including_what_is_excluded_is_refused_and_nothing_is_saved(
    tg: FakeTelegram, db: Path, src: FakeSource
):
    with running(tg, db, src):
        screen = press_button(tg, categories(tg, "Rennrad"), "Browse")
        screen = press_button(tg, screen, "🚫 Auto, Rad & Boot")
        tg.press(ADMIN, screen_data(screen, "Include"), query_id="inc", message_id=CARD_ID)
        wait_until(lambda: any(
            "text" in (r.json or {}) for r in by_method(tg, "answerCallbackQuery")))
    assert stored(db, "kleinanzeigen", "Rennrad")["categories"] == {"include": [217], "exclude": [1]}
    assert any("both" in str(r.json) for r in by_method(tg, "answerCallbackQuery"))


def screen_data(screen: TgRequest, label: str) -> str:
    from .test_menu import data_of
    return data_of(screen, label)


def test_removing_a_category(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        done = press_button(tg, categories(tg, "Rennrad"), "❌ Exclude: Auto, Rad & Boot (1)")
        wait_until(lambda: bool(src.applied))
    assert stored(db, "kleinanzeigen", "Rennrad")["categories"] == {"include": [217]}
    assert "Removed 1." in done.text and "❌ Exclude: Auto, Rad & Boot (1)" not in labels(done)
    assert src.applied[-1][1] == [Reseed("Rennrad")]


def test_removing_the_last_category_removes_the_block(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        screen = press_button(tg, categories(tg, "Rennrad"), "❌ Exclude: Auto, Rad & Boot (1)")
        press_button(tg, screen, "❌ Include: Fahrräder (217)")
    assert "categories" not in stored(db, "kleinanzeigen", "Rennrad")


def test_clear_all_removes_the_include_and_exclude_keys_and_the_block(
    tg: FakeTelegram, db: Path, src: FakeSource
):
    with running(tg, db, src):
        done = press_button(tg, categories(tg, "Rennrad"), "Clear all")
        wait_until(lambda: bool(src.applied))
    assert "categories" not in stored(db, "kleinanzeigen", "Rennrad")
    assert "categories changed" in done.text and "Clear all" not in labels(done)
    assert src.applied[-1][1] == [Reseed("Rennrad")]


def test_clear_all_is_offered_only_when_a_category_is_set(
    tg: FakeTelegram, db: Path, src: FakeSource
):
    with running(tg, db, src):
        screen = categories(tg, "bare")
    assert "Clear all" not in labels(screen)


def add_by_id(tg: FakeTelegram, screen: TgRequest, text: str) -> TgRequest:
    tg.press(ADMIN, screen_data(screen, "Add by id"), query_id="add", message_id=CARD_ID)
    wait_until(lambda: len(sent(tg)) == 1)
    tg.message(ADMIN, text, reply_to=sent(tg)[0].result_id)
    wait_until(lambda: len(sent(tg)) == 2)
    return sent(tg)[1]


def test_add_by_id_includes_the_comma_separated_ids(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        fresh = add_by_id(tg, categories(tg, "Rennrad"), "220, 216, 217")
    assert stored(db, "kleinanzeigen", "Rennrad")["categories"] == {
        "include": [217, 220, 216], "exclude": [1]}
    assert "Included 220, 216." in fresh.text
    assert sent(tg)[0].result_id in deleted(tg)


def test_an_unknown_id_is_refused_with_a_fresh_prompt_and_nothing_saved(
    tg: FakeTelegram, db: Path, src: FakeSource
):
    src.check_error = ConfigError("Watch 'bare'.categories.include: unknown category id 999")
    with running(tg, db, src):
        fresh = add_by_id(tg, categories(tg, "bare"), "999")
    assert fresh.text.startswith("Not changed: Watch 'bare'.categories.include: unknown category id 999")
    assert "categories" not in stored(db, "kleinanzeigen", "bare")
    assert not src.applied


def test_ids_must_be_numbers(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        fresh = add_by_id(tg, categories(tg, "bare"), "bikes")
    assert fresh.text.startswith("Not changed: Send category ids")
    assert "categories" not in stored(db, "kleinanzeigen", "bare")


def test_the_tree_is_fetched_once_for_the_process(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        screen = categories(tg, "Rennrad")
        screen = press_button(tg, screen, "Browse")
        screen = press_button(tg, screen, "Freizeit, Hobby")
        screen = press_button(tg, screen, "✅ Fahrräder")
        screen = press_button(tg, screen, "⬅ Back")
        screen = press_button(tg, screen, "⬅ Back")
        press_button(tg, screen, "⬅ Back")
        press_button(tg, edits(tg)[-1], "Browse")
    assert src.tree_fetches == 1


def test_a_failed_fetch_is_reported_saves_nothing_and_is_tried_again(
    tg: FakeTelegram, db: Path, src: FakeSource
):
    src.category_error = ConfigError("could not load the category tree: boom")
    with running(tg, db, src):
        screen = categories(tg, "Rennrad")
        assert "Names unavailable: could not load the category tree: boom" in screen.text
        assert "❌ Include: 217" in labels(screen)  # ids without names
        tg.press(ADMIN, screen_data(screen, "Browse"), query_id="b", message_id=CARD_ID)
        wait_until(lambda: any(
            "boom" in str(r.json) for r in by_method(tg, "answerCallbackQuery")))
        src.category_error = None
        browse = press_button(tg, screen, "Browse")
    assert "Freizeit, Hobby" in labels(browse)
    assert stored(db, "kleinanzeigen", "Rennrad")["categories"] == {"include": [217], "exclude": [1]}
    assert src.tree_fetches == 3
