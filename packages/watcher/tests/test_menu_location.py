"""The Location picker and Radius of the Menu (spec decision 11): a city is asked for, the Source
suggests places as buttons, the chosen one is stored with its id and the radius."""

from __future__ import annotations

from pathlib import Path
import pytest
from tgpost.testing import FakeTelegram, TgRequest
from watchconfig import ConfigError

from watcher.menu import menu_button
from watcher.source import Place, Reseed
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import by_method
from .test_live import Sources
from .test_menu import KA, MD, seed, card, data_of, edits, labels
from .test_menu_prompts import CARD_ID, deleted, press_field, prompt_id, sent, stored
from .test_orchestrator import ADMIN, Running

LEIPZIG = [Place(4233, "Leipzig - Sachsen"), Place(5001, "Leipzig - Nordsachsen")]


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
    source.places = {"leipzig": LEIPZIG, "berlin": [Place(3331, "Berlin")]}
    return source


def running(tg: FakeTelegram, db: Path, src: FakeSource) -> Running:
    return Running([src], tg, db, source_builder=Sources())


def ask_city(tg: FakeTelegram, name: str, city: str) -> TgRequest:
    """Press [Location] on the Watch's card and reply with `city`: the suggestions message."""
    prompt = press_field(tg, ADMIN, "kleinanzeigen", name, "Location")
    tg.message(ADMIN, city, reply_to=prompt_id(prompt))
    wait_until(lambda: len(sent(tg)) == 2)
    return sent(tg)[1]


def press_on(tg: FakeTelegram, req: TgRequest, label: str, message_id: int) -> None:
    tg.press(ADMIN, data_of(req, label), query_id=f"x{len(by_method(tg, 'answerCallbackQuery'))}", message_id=message_id)


# ---- the card ---------------------------------------------------------------------------------
def test_the_card_offers_location_and_radius_only_when_a_location_is_set(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        tg.press(ADMIN, menu_button(*card("kleinanzeigen", "Rennrad")), message_id=CARD_ID)
        tg.press(ADMIN, menu_button(*card("kleinanzeigen", "bare")), message_id=CARD_ID, query_id="b")
        wait_until(lambda: len(edits(tg)) == 2)
    with_place, nationwide = edits(tg)
    assert {"Location", "Radius"} <= set(labels(with_place))
    assert "Location" in labels(nationwide) and "Radius" not in labels(nationwide)


def test_mydealz_has_no_location_button(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        tg.press(ADMIN, menu_button(*card("mydealz", "tv")), message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 1)
    assert "Location" not in labels(edits(tg)[0]) and "Radius" not in labels(edits(tg)[0])


# ---- picking a place ----------------------------------------------------------------------------
def test_the_prompt_has_nationwide_and_cancel_and_the_current_place(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        prompt = press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Location")
    assert "Leipzig, 20 km" in prompt.text
    assert labels(prompt) == ["Nationwide", "Cancel"]


def test_several_suggestions_are_offered_not_silently_the_first(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        suggestions = ask_city(tg, "Rennrad", "Leipzig")
    assert labels(suggestions) == ["Leipzig - Sachsen", "Leipzig - Nordsachsen", "Type again", "Cancel"]
    assert src.place_queries == ["Leipzig"]
    assert stored(db, "kleinanzeigen", "Rennrad")["location_id"] == 4233  # nothing saved yet


def test_at_most_eight_suggestions_are_offered(tg: FakeTelegram, db: Path, src: FakeSource):
    src.places["x"] = [Place(100 + i, f"Ort {i}") for i in range(12)]
    with running(tg, db, src):
        suggestions = ask_city(tg, "Rennrad", "x")
    assert labels(suggestions)[:-2] == [f"Ort {i}" for i in range(8)]


def test_choosing_a_place_keeps_the_radius_without_asking_and_reseeds(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        prompt_msg = press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Location")
        tg.message(ADMIN, "Leipzig", reply_to=prompt_id(prompt_msg))
        wait_until(lambda: len(sent(tg)) == 2)
        suggestions = sent(tg)[1]
        sid = prompt_id(suggestions)
        press_on(tg, suggestions, "Leipzig - Nordsachsen", sid)
        wait_until(lambda: len(sent(tg)) == 3)
        wait_until(lambda: bool(src.applied))
    watch = stored(db, "kleinanzeigen", "Rennrad")
    assert (watch["location"], watch["location_id"], watch["radius_km"]) == (
        "Leipzig - Nordsachsen", 5001, 20)
    fresh = sent(tg)[2]
    assert "Location is now Leipzig - Nordsachsen, 20 km." in fresh.text
    assert "seeded again silently" in fresh.text
    assert "Radius" in labels(fresh)
    assert {sid, CARD_ID} <= set(deleted(tg))
    assert src.applied[-1][1] == [Reseed("Rennrad")]


def test_a_nationwide_watch_asks_for_a_radius_before_saving(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        suggestions = ask_city(tg, "bare", "Berlin")
        sid = prompt_id(suggestions)
        press_on(tg, suggestions, "Berlin", sid)
        wait_until(lambda: len(edits(tg)) == 2)  # card edit, then the radius screen
        radius = edits(tg)[-1]
        assert labels(radius)[:8] == ["5 km", "10 km", "20 km", "30 km", "50 km", "100 km",
                                      "150 km", "200 km"]
        assert "location" not in stored(db, "kleinanzeigen", "bare")  # not saved yet
        press_on(tg, radius, "50 km", sid)
        wait_until(lambda: len(sent(tg)) == 3)
        wait_until(lambda: bool(src.applied))
    watch = stored(db, "kleinanzeigen", "bare")
    assert (watch["location"], watch["location_id"], watch["radius_km"]) == ("Berlin", 3331, 50)
    assert "Location is now Berlin, 50 km." in sent(tg)[2].text
    assert src.applied[-1][1] == [Reseed("bare")]
    assert sid in deleted(tg)


def test_type_again_asks_for_another_city(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        suggestions = ask_city(tg, "bare", "Leipzig")
        sid = prompt_id(suggestions)
        press_on(tg, suggestions, "Type again", sid)
        wait_until(lambda: len(sent(tg)) == 3)
        again = sent(tg)[2]
        tg.message(ADMIN, "Berlin", reply_to=prompt_id(again))
        wait_until(lambda: len(sent(tg)) == 4)
    assert sid in deleted(tg)
    assert labels(sent(tg)[3]) == ["Berlin", "Type again", "Cancel"]


def test_no_suggestion_gives_the_error_and_a_fresh_prompt(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        prompt = press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Location")
        tg.message(ADMIN, "Nirgendwo", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
    again = sent(tg)[1]
    assert again.text.startswith("Not changed: no place found for 'Nirgendwo'.")
    assert labels(again) == ["Nationwide", "Cancel"]
    assert prompt_id(prompt) in deleted(tg)
    assert stored(db, "kleinanzeigen", "Rennrad")["location_id"] == 4233


def test_a_blocked_lookup_reports_the_error_and_saves_nothing(tg: FakeTelegram, db: Path, src: FakeSource):
    src.place_error = ConfigError("the location lookup for 'Leipzig' was blocked by Kleinanzeigen")
    with running(tg, db, src):
        prompt = press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Location")
        tg.message(ADMIN, "Leipzig", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
    shown = sent(tg)[1]
    assert shown.text.startswith("Not changed: the location lookup for 'Leipzig' was blocked")
    assert "Kleinanzeigen Watch 'Rennrad'" in shown.text  # the card follows
    assert stored(db, "kleinanzeigen", "Rennrad")["location_id"] == 4233


def test_nationwide_removes_location_id_and_radius_together(tg: FakeTelegram, db: Path, src: FakeSource):
    with running(tg, db, src):
        prompt = press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Location")
        tg.press(ADMIN, data_of(prompt, "Nationwide"), query_id="n", message_id=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
        wait_until(lambda: bool(src.applied))
    watch = stored(db, "kleinanzeigen", "Rennrad")
    assert not {"location", "location_id", "radius_km"} & set(watch)
    fresh = sent(tg)[1]
    assert "seeded again silently" in fresh.text and "Radius" not in labels(fresh)
    assert src.applied[-1][1] == [Reseed("Rennrad")]


# ---- the radius ---------------------------------------------------------------------------------
def test_the_radius_button_marks_the_current_one_and_a_press_changes_only_the_radius(
    tg: FakeTelegram, db: Path, src: FakeSource
):
    with running(tg, db, src):
        tg.press(ADMIN, menu_button(*card("kleinanzeigen", "Rennrad")), message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 1)
        tg.press(ADMIN, data_of(edits(tg)[0], "Radius"), query_id="r", message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 2)
        screen = edits(tg)[1]
        assert "✅ 20 km" in labels(screen) and "50 km" in labels(screen)
        tg.press(ADMIN, data_of(screen, "50 km"), query_id="r2", message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 3)
        wait_until(lambda: bool(src.applied))
    watch = stored(db, "kleinanzeigen", "Rennrad")
    assert (watch["location"], watch["location_id"], watch["radius_km"]) == ("Leipzig", 4233, 50)
    assert "Radius: 50 km" in edits(tg)[2].text and "radius_km changed" in edits(tg)[2].text
    assert src.applied[-1][1] == [Reseed("Rennrad")]


def test_the_radius_screen_is_refused_for_a_nationwide_watch(tg: FakeTelegram, db: Path, src: FakeSource):
    from watcher.adminchat import watch_token
    with running(tg, db, src):
        tg.press(ADMIN, menu_button("rs", "kleinanzeigen", watch_token("bare")), query_id="r",
                 message_id=CARD_ID)
        wait_until(lambda: bool(by_method(tg, "answerCallbackQuery")))
    assert edits(tg) == []
    answers = by_method(tg, "answerCallbackQuery")
    assert answers[0].json["text"] == "Set a location first."
