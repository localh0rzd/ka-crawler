"""Term-list screens of the Menu (spec decision 10): each term a button that removes it, [Add] with
comma-separated terms, [Clear all]; for Match all / any / none and mydealz Groups and Merchants."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tgpost.testing import FakeTelegram, TgRequest

from watcher.menu import menu_button
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import by_method
from .test_live import Sources
from .test_menu import KA, MD, card, data_of, edits, labels
from .test_orchestrator import ADMIN, Running

CARD_ID = 8000


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": KA, "mydealz": {**MD, "watches": [
            *MD["watches"],
            {"name": "shops", "groups": {"include": ["tech"]},
             "merchants": {"include": ["amazon"], "exclude": ["ebay"]}}]}})
    return path


def stored(db: Path, source: str, name: str) -> dict[str, Any]:
    with WatchStore(db) as store:
        return next(w for w in store.watches(source) if w["name"] == name)


def running(tg: FakeTelegram, db: Path, *live: FakeSource) -> Running:
    return Running(list(live), tg, db, source_builder=Sources())


def sent(tg: FakeTelegram) -> list[TgRequest]:
    return by_method(tg, "sendMessage")


def press_button(tg: FakeTelegram, shown: TgRequest, label: str) -> TgRequest:
    count = len(edits(tg))
    tg.press(ADMIN, data_of(shown, label), query_id=f"p{count}", message_id=CARD_ID)
    wait_until(lambda: len(edits(tg)) == count + 1)
    return edits(tg)[-1]


def open_card(tg: FakeTelegram, source: str, name: str) -> TgRequest:
    tg.press(ADMIN, menu_button(*card(source, name)), query_id="c", message_id=CARD_ID)
    wait_until(lambda: len(edits(tg)) == 1)
    return edits(tg)[-1]


def match_list(tg: FakeTelegram, source: str, name: str, which: str) -> TgRequest:
    return press_button(tg, press_button(tg, open_card(tg, source, name), "Match ▸"), which)


def add_terms(tg: FakeTelegram, screen: TgRequest, text: str) -> TgRequest:
    """Press [Add] and answer the prompt; the fresh card that follows."""
    tg.press(ADMIN, data_of(screen, "Add"), query_id="add", message_id=CARD_ID)
    wait_until(lambda: len(sent(tg)) == 1)
    tg.message(ADMIN, text, reply_to=sent(tg)[0].result_id)
    wait_until(lambda: len(sent(tg)) == 2)
    return sent(tg)[1]


def test_the_match_screen_has_a_list_button_each_and_the_list_shows_its_terms(
    tg: FakeTelegram, db: Path
):
    with running(tg, db):
        screen = press_button(tg, open_card(tg, "kleinanzeigen", "Rennrad"), "Match ▸")
        assert {"All ▸", "Any ▸", "None ▸"} <= set(labels(screen))
        listing = press_button(tg, screen, "Any ▸")
    assert labels(listing) == ["❌ carbon", "❌ alu", "Add", "Clear all", "⬅ Back", "↩ Card", "🏠 Menu"]
    assert "Match any" in listing.text and "carbon, alu" in listing.text


def test_several_terms_in_one_reply_are_added_and_duplicates_ignored(tg: FakeTelegram, db: Path):
    with running(tg, db):
        listing = match_list(tg, "kleinanzeigen", "Rennrad", "Any ▸")
        fresh = add_terms(tg, listing, " Gravel, alu ,, titan ,gravel")
    assert stored(db, "kleinanzeigen", "Rennrad")["match"]["any"] == [
        "carbon", "alu", "Gravel", "titan"]
    assert fresh.text.startswith("Added 'Gravel', 'titan'.")


def test_an_escaped_comma_stays_inside_one_term(tg: FakeTelegram, db: Path):
    with running(tg, db):
        listing = match_list(tg, "kleinanzeigen", "Rennrad", "Any ▸")
        add_terms(tg, listing, r"foo\, bar, baz, a\b")
    assert stored(db, "kleinanzeigen", "Rennrad")["match"]["any"] == [
        "carbon", "alu", "foo, bar", "baz", "a\\b"]


@pytest.mark.parametrize("reply, note", [("titan", "Added 'titan'."), ("alu", "nothing new")])
def test_after_adding_terms_the_term_list_follows_not_the_card(
    tg: FakeTelegram, db: Path, reply: str, note: str
):
    with running(tg, db):
        listing = match_list(tg, "kleinanzeigen", "Rennrad", "Any ▸")
        fresh = add_terms(tg, listing, reply)
    assert note in fresh.text.splitlines()[0]
    assert "Match any" in fresh.text and "Press ❌ to remove a term" in fresh.text
    assert labels(fresh)[-5:] == ["Add", "Clear all", "⬅ Back", "↩ Card", "🏠 Menu"]
    assert "Match ▸" not in labels(fresh)


def test_a_reply_with_only_known_terms_changes_nothing(tg: FakeTelegram, db: Path):
    with running(tg, db):
        listing = match_list(tg, "kleinanzeigen", "Rennrad", "Any ▸")
        fresh = add_terms(tg, listing, "CARBON")
    assert stored(db, "kleinanzeigen", "Rennrad")["match"]["any"] == ["carbon", "alu"]
    assert "nothing new" in fresh.text


def test_an_empty_reply_is_refused_with_a_new_prompt(tg: FakeTelegram, db: Path):
    with running(tg, db):
        listing = match_list(tg, "kleinanzeigen", "Rennrad", "Any ▸")
        reply = add_terms(tg, listing, " , ")
    assert reply.text.startswith("Not changed: Send at least one term.")


def test_adding_to_an_unset_list_creates_the_block(tg: FakeTelegram, db: Path):
    with running(tg, db):
        listing = match_list(tg, "mydealz", "tv", "None ▸")
        assert labels(listing) == ["Add", "⬅ Back", "↩ Card", "🏠 Menu"]
        add_terms(tg, listing, "gebraucht")
    assert stored(db, "mydealz", "tv")["match"] == {"none": ["gebraucht"]}


def test_removing_a_term_stays_on_the_list_and_the_last_one_removes_the_key(
    tg: FakeTelegram, db: Path
):
    with running(tg, db):
        listing = match_list(tg, "mydealz", "Kaffee", "All ▸")
        assert labels(listing)[0] == "❌ bohnen"
        after = press_button(tg, listing, "❌ bohnen")
    assert "match" not in stored(db, "mydealz", "Kaffee")  # the empty match block goes too
    assert labels(after) == ["Add", "⬅ Back", "↩ Card", "🏠 Menu"] and after.text.startswith("Removed 'bohnen'.")


def test_removing_one_of_several_keeps_the_others(tg: FakeTelegram, db: Path):
    with running(tg, db):
        listing = match_list(tg, "kleinanzeigen", "Rennrad", "Any ▸")
        after = press_button(tg, listing, "❌ carbon")
    assert stored(db, "kleinanzeigen", "Rennrad")["match"]["any"] == ["alu"]
    assert labels(after)[0] == "❌ alu"


def test_a_press_on_a_term_that_moved_removes_nothing_wrong(tg: FakeTelegram, db: Path):
    with running(tg, db):
        listing = match_list(tg, "kleinanzeigen", "Rennrad", "Any ▸")
        old_data = data_of(listing, "❌ alu")  # index 1
        press_button(tg, listing, "❌ carbon")  # now only alu, at index 0
        tg.press(ADMIN, old_data, query_id="late", message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 5)
    assert stored(db, "kleinanzeigen", "Rennrad")["match"]["any"] == ["alu"]
    assert "already gone" in edits(tg)[-1].text


def test_clear_all_removes_the_key_and_keeps_siblings(tg: FakeTelegram, db: Path):
    with running(tg, db):
        listing = match_list(tg, "kleinanzeigen", "Rennrad", "Any ▸")
        after = press_button(tg, listing, "Clear all")
    match = stored(db, "kleinanzeigen", "Rennrad")["match"]
    assert match == {"price": {"max": 500}}
    assert "Clear all" not in labels(after) and after.text.startswith("Match any cleared.")


def test_back_returns_to_the_match_screen(tg: FakeTelegram, db: Path):
    with running(tg, db):
        listing = match_list(tg, "kleinanzeigen", "Rennrad", "Any ▸")
        back = press_button(tg, listing, "⬅ Back")
    assert "Regex" in labels(back)


def test_long_terms_still_fit_the_callback_data(tg: FakeTelegram, db: Path):
    long_term = "x" * 300
    with running(tg, db):
        listing = match_list(tg, "kleinanzeigen", "bare", "All ▸")
        add_terms(tg, listing, f"{long_term}, ä{'ö' * 100}")
        tg.press(ADMIN, menu_button("tl", "kleinanzeigen", card("kleinanzeigen", "bare")[2], "ma"),
                 query_id="again", message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 4)
        shown = edits(tg)[-1]
        data = [b["callback_data"] for row in shown.json["reply_markup"]["inline_keyboard"]
                for b in row]
        assert all(len(d.encode()) <= 64 for d in data)
        assert labels(shown)[0].startswith("❌ x") and len(labels(shown)[0]) < 60
        removed = press_button(tg, shown, labels(shown)[0])
    assert stored(db, "kleinanzeigen", "bare")["match"]["all"] == ["ä" + "ö" * 100]
    assert labels(removed)[0].startswith("❌ ä")


def test_groups_and_merchants_open_include_and_exclude_lists(tg: FakeTelegram, db: Path):
    with running(tg, db):
        shown = open_card(tg, "mydealz", "shops")
        assert {"Groups ▸", "Merchants ▸"} <= set(labels(shown))
        groups = press_button(tg, shown, "Merchants ▸")
        assert "Include: amazon" in groups.text and "Exclude: ebay" in groups.text
        include = press_button(tg, groups, "Include ▸")
        assert labels(include)[0] == "❌ amazon"
        back = press_button(tg, include, "⬅ Back")
        assert "Exclude ▸" in labels(back)
        card_again = press_button(tg, back, "⬅ Back")
    assert "Merchants include: amazon" in card_again.text


def test_the_ka_card_has_no_groups_and_merchants(tg: FakeTelegram, db: Path):
    with running(tg, db):
        shown = open_card(tg, "kleinanzeigen", "Rennrad")
    assert "Groups ▸" not in labels(shown)


def test_a_term_both_included_and_excluded_is_refused(tg: FakeTelegram, db: Path):
    with running(tg, db):
        groups = press_button(tg, open_card(tg, "mydealz", "shops"), "Merchants ▸")
        exclude = press_button(tg, groups, "Exclude ▸")
        tg.press(ADMIN, data_of(exclude, "Add"), query_id="add", message_id=CARD_ID)
        wait_until(lambda: len(sent(tg)) == 1)
        tg.message(ADMIN, "ebay2, Amazon, amazon", reply_to=sent(tg)[0].result_id)
        wait_until(lambda: len(sent(tg)) == 2)
    assert stored(db, "mydealz", "shops")["merchants"] == {"include": ["amazon"], "exclude": ["ebay"]}
    assert sent(tg)[1].text.startswith("Not changed: ") and "amazon" in sent(tg)[1].text
    assert "Send the terms to add" in sent(tg)[1].text


def test_clearing_both_lists_of_a_group_removes_the_block(tg: FakeTelegram, db: Path):
    with running(tg, db):
        groups = press_button(tg, open_card(tg, "mydealz", "shops"), "Merchants ▸")
        cleared = press_button(tg, press_button(tg, groups, "Include ▸"), "Clear all")
        groups = press_button(tg, cleared, "⬅ Back")
    assert stored(db, "mydealz", "shops")["merchants"] == {"exclude": ["ebay"]}
    assert "Include: —" in groups.text and "Exclude: ebay" in groups.text
