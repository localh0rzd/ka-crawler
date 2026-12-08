"""The Menu skeleton (spec decisions 2, 3, 7, 8, 9, 15): Home, the flat Watches screen and the
Watch card, all rewritten in place, seen through the fake Telegram and a running Orchestrator."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import pytest
from ka_crawler.store import Store as KaStore
from md_crawler.store import Store as MdStore
from tgpost.testing import FakeTelegram, TgRequest

from watcher.adminchat import encode_callback, watch_token
from watcher.menu import PAGE_SIZE, menu_button
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import buttons, by_method, texts
from .test_live import Sources
from .test_orchestrator import ADMIN, Running

MESSAGE = 8000  # the message every press in these tests is on (FakeTelegram.press default)

KA = {"searches": [
    {"name": "Rennrad", "term": "rennrad", "location": "Leipzig", "location_id": 4233,
     "radius_km": 20, "private_only": True,
     "categories": {"include": [217], "exclude": [1]},
     "match": {"any": ["carbon", "alu"], "price": {"max": 500}}},
    {"name": "bare", "term": "gravel"},
]}
MD = {"interval": 90, "watches": [
    {"name": "Kaffee", "match": {"all": ["bohnen"]}, "min_temperature": 100},
    {"name": "tv", "types": ["deal"], "free_only": False},
]}


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    return path


def edits(tg: FakeTelegram) -> list[TgRequest]:
    return by_method(tg, "editMessageText")


def press(tg: FakeTelegram, screen: str, *args: str, query: str = "q1") -> None:
    tg.press(ADMIN, menu_button(screen, *args), query_id=query, message_id=MESSAGE)


def labels(req: TgRequest) -> list[str]:
    return [label for label, _ in buttons(req)]


def data_of(req: TgRequest, label: str) -> str:
    return dict(buttons(req))[label]


def seed(db: Path, source: str, name: str) -> None:
    """The Watch has run before (a paused one then offers Resume, not Start)."""
    store = KaStore(db) if source == "kleinanzeigen" else MdStore(db)
    try:
        store.mark_seeded(name)
    finally:
        store.close()


def card(source: str, name: str) -> tuple[str, str, str]:
    return ("wc", source, watch_token(name))


# ---- Home ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("command", ["/menu", "/start"])
def test_menu_and_start_send_home(tg: FakeTelegram, db: Path, command: str):
    with Running([], tg, db):
        tg.message(ADMIN, command)
        wait_until(lambda: bool(texts(tg)))
    [home] = by_method(tg, "sendMessage")
    assert labels(home) == ["Watches", "Add Watch", "Chats", "Settings"]


def test_home_to_watches_to_card_to_more_and_back_edits_one_message(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.message(ADMIN, "/menu")
        wait_until(lambda: bool(texts(tg)))
        [home] = by_method(tg, "sendMessage")
        tg.press(ADMIN, data_of(home, "Watches"), message_id=MESSAGE)
        wait_until(lambda: len(edits(tg)) == 1)
        watches = edits(tg)[0]
        tg.press(ADMIN, data_of(watches, "md · Kaffee"), message_id=MESSAGE)
        wait_until(lambda: len(edits(tg)) == 2)
        shown = edits(tg)[1]
        tg.press(ADMIN, data_of(shown, "More ▸"), message_id=MESSAGE)
        wait_until(lambda: len(edits(tg)) == 3)
        more = edits(tg)[2]
        tg.press(ADMIN, data_of(more, "⬅ Back"), message_id=MESSAGE)
        wait_until(lambda: len(edits(tg)) == 4)
        tg.press(ADMIN, data_of(edits(tg)[3], "⬅ Watches"), message_id=MESSAGE)
        wait_until(lambda: len(edits(tg)) == 5)
        tg.press(ADMIN, data_of(edits(tg)[4], "⬅ Back"), message_id=MESSAGE)
        wait_until(lambda: len(edits(tg)) == 6)
    assert len(by_method(tg, "sendMessage")) == 1  # Home was the only message sent
    assert {r.json["message_id"] for r in edits(tg) if r.json} == {MESSAGE}
    assert edits(tg)[3].text == shown.text  # Back from More is the same card
    assert labels(edits(tg)[5]) == ["Watches", "Add Watch", "Chats", "Settings"]
    assert labels(more) == ["Edit as YAML", "Remove", "⬅ Back", "🏠 Menu"]
    assert len(by_method(tg, "answerCallbackQuery")) == 6


def test_chats_opens_the_chats_report_add_lists_the_sources_and_settings_lists_those_with_settings(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        press(tg, "chats")
        wait_until(lambda: bool(texts(tg)))
        press(tg, "add")
        press(tg, "settings")
        wait_until(lambda: len(edits(tg)) == 2)
    assert "No known chats" in texts(tg)[0]
    add, settings = edits(tg)
    assert labels(add) == ["Kleinanzeigen", "mydealz", "⬅ Back", "🏠 Menu"]
    assert labels(settings) == ["Kleinanzeigen", "mydealz", "Hearted chat", "⬅ Back", "🏠 Menu"]


# ---- the Watches screen -------------------------------------------------------------------------
def test_the_watches_screen_is_one_flat_list_of_both_sources_with_tags_and_pauses(
    tg: FakeTelegram, db: Path
):
    with WatchStore(db) as store:
        store.set_paused("mydealz", "tv", True)
    with Running([], tg, db):
        press(tg, "wl", "0")
        wait_until(lambda: bool(edits(tg)))
    [screen] = edits(tg)
    assert labels(screen)[:4] == ["KA · Rennrad", "KA · bare", "md · Kaffee", "md · tv ⏸"]
    assert data_of(screen, "KA · Rennrad") == menu_button(*card("kleinanzeigen", "Rennrad"))
    assert "Kleinanzeigen: 2 Watches" in screen.text
    assert "mydealz: 2 Watches, 1 paused" in screen.text
    assert "Page" not in screen.text and "▶" not in labels(screen)


def test_the_watches_screen_pages_past_twenty(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        for i in range(PAGE_SIZE + 1):  # 4 + 21 Watches
            store.upsert_watch("mydealz", {"name": f"w{i:02}"})
    with Running([], tg, db):
        press(tg, "wl", "0")
        wait_until(lambda: len(edits(tg)) == 1)
        first = edits(tg)[0]
        press(tg, "wl", "1")
        wait_until(lambda: len(edits(tg)) == 2)
        second = edits(tg)[1]
        press(tg, "wl", "99")  # out of range: the last page
        wait_until(lambda: len(edits(tg)) == 3)
    watch_buttons = lambda req: [b for b in labels(req) if " · " in b]  # noqa: E731
    assert len(watch_buttons(first)) == PAGE_SIZE and "▶" in labels(first)
    assert "◀" not in labels(first) and "Page 1 of 2" in first.text
    assert watch_buttons(second) == [f"md · w{i:02}" for i in range(16, 21)] \
        or len(watch_buttons(second)) == 25 - PAGE_SIZE
    assert "◀" in labels(second) and "▶" not in labels(second)
    assert edits(tg)[2].text == second.text


def test_without_watches_the_screen_says_so(tg: FakeTelegram, tmp_path: Path):
    with Running([], tg, tmp_path / "empty.db"):
        tg.message(ADMIN, "/list")
        wait_until(lambda: bool(texts(tg)))
    assert "No Watches yet" in texts(tg)[0]


# ---- the Watch card -----------------------------------------------------------------------------
def test_the_card_lists_every_field_of_a_kleinanzeigen_watch_with_unset_and_defaults(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        press(tg, *card("kleinanzeigen", "Rennrad"))
        press(tg, *card("kleinanzeigen", "bare"))
        wait_until(lambda: len(edits(tg)) == 2)
    full, bare = (r.text for r in edits(tg))
    assert full.splitlines()[0] == "Kleinanzeigen Watch 'Rennrad'"
    assert "Chat: default" in full
    for line in ["Term: rennrad", "Location: Leipzig", "Radius: 20 km",
                 "Categories include: 217", "Categories exclude: 1",
                 "Match all: —", "Match any: carbon, alu", "Match none: —", "Regex: —",
                 "Price min: —", "Price max: 500 €", "Private only: yes", "Shipping: any (default)",
                 "Backfill: no (default)"]:
        assert line in full.splitlines(), line
    for line in ["Term: gravel", "Location: —", "Radius: —", "Private only: no (default)"]:
        assert line in bare.splitlines(), line


def test_the_card_lists_every_field_of_a_mydealz_watch(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        press(tg, *card("mydealz", "tv"))
        press(tg, *card("mydealz", "Kaffee"))
        wait_until(lambda: len(edits(tg)) == 2)
    tv, kaffee = (r.text.splitlines() for r in edits(tg))
    for line in ["Types: deal", "Min temperature: —", "Groups include: —", "Merchants exclude: —",
                 "Free only: no", "Exclude local: no (default)", "Backfill: no (default)"]:
        assert line in tv, line
    assert "Types: deal, voucher (default)" in kaffee
    assert "Min temperature: 100.0 °" in kaffee or "Min temperature: 100 °" in kaffee
    assert "Match all: bohnen" in kaffee


def test_the_card_names_the_paused_state_and_the_chat_title(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.set_paused("mydealz", "tv", True)
        store.upsert_watch("mydealz", {"name": "tv", "types": ["deal"], "chat_id": -555})
    seed(db, "mydealz", "tv")
    with Running([], tg, db):
        press(tg, *card("mydealz", "tv"))
        wait_until(lambda: bool(edits(tg)))
    [shown] = edits(tg)
    assert shown.text.splitlines()[0] == "mydealz Watch 'tv' ⏸ paused"
    assert "Chat: -555" in shown.text
    shown_labels = labels(shown)
    assert [x for x in shown_labels if x in {"Match ▸", "Min temperature", "Resume",
            "Post current matches", "Name", "Chat", "More ▸", "⬅ Watches"}] == [
        "Match ▸", "Min temperature", "Chat", "Resume", "Post current matches", "Name",
        "More ▸", "⬅ Watches"]


def test_pause_and_resume_edit_the_card_in_place_with_a_note(tg: FakeTelegram, db: Path):
    seed(db, "mydealz", "tv")
    src = FakeSource("mydealz")
    with Running([src], tg, db, source_builder=Sources()):
        wait_until(lambda: src.polls >= 1)
        press(tg, "pause", *card("mydealz", "tv")[1:])
        wait_until(lambda: len(edits(tg)) == 1)
        press(tg, "resume", *card("mydealz", "tv")[1:])
        wait_until(lambda: len(edits(tg)) == 2)
    paused, resumed = edits(tg)
    assert paused.text.startswith("Paused 'tv'") and "⏸ paused" in paused.text
    assert "Resume" in labels(paused)
    assert resumed.text.startswith("Resumed 'tv'") and "⏸" not in resumed.text
    assert "Pause" in labels(resumed)
    assert not by_method(tg, "sendMessage")
    with WatchStore(db) as store:
        assert store.paused_names("mydealz") == set()


def test_post_current_matches_asks_the_running_source_and_notes_it_on_the_card(
    tg: FakeTelegram, db: Path
):
    src = FakeSource("mydealz")
    with Running([src], tg, db, source_builder=Sources()):
        wait_until(lambda: src.polls >= 1)
        press(tg, "post", *card("mydealz", "tv")[1:])
        wait_until(lambda: bool(edits(tg)))
        wait_until(lambda: any(changes for _, changes in src.applied))
    assert "posts the matches that are online now" in edits(tg)[0].text
    assert edits(tg)[0].text.splitlines()[2].startswith("mydealz Watch 'tv'")


def test_change_chat_and_remove_keep_their_existing_flows(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=Sources()):
        tg.press(ADMIN, encode_callback("chgchat", "mydealz", watch_token("tv")))
        tg.press(ADMIN, encode_callback("remove", "mydealz", watch_token("tv")))
        wait_until(lambda: len(texts(tg)) == 2)
    chat, remove = by_method(tg, "sendMessage")
    assert "Where should 'tv' post?" in chat.text
    assert labels(remove) == ["Confirm", "Cancel"]


# ---- stale presses ------------------------------------------------------------------------------
@pytest.mark.parametrize("screen", ["wc", "wm", "pause", "resume", "post"])
def test_a_removed_watch_turns_every_press_into_no_longer_exists(
    tg: FakeTelegram, db: Path, screen: str
):
    token = watch_token("tv")
    with WatchStore(db) as store:
        store.remove_watch("mydealz", "tv")
    with Running([], tg, db, source_builder=Sources()):
        press(tg, screen, "mydealz", token)
        wait_until(lambda: bool(edits(tg)))
    [stale] = edits(tg)
    assert stale.text == "This Watch no longer exists."
    assert buttons(stale) == [("⬅ Watches", menu_button("wl", "0")), ("🏠 Menu", menu_button("home"))]


def test_a_renamed_watch_makes_the_old_card_stale(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=Sources()):
        tg.message(ADMIN, "/rename tv television")
        wait_until(lambda: bool(texts(tg)))
        press(tg, *card("mydealz", "tv"))
        press(tg, *card("mydealz", "television"))
        wait_until(lambda: len(edits(tg)) == 2)
    old, new = edits(tg)
    assert old.text == "This Watch no longer exists."
    assert new.text.startswith("mydealz Watch 'television'")


def test_an_unknown_menu_button_is_answered(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        press(tg, "nope")
        wait_until(lambda: bool(by_method(tg, "answerCallbackQuery")))
    assert "no longer valid" in by_method(tg, "answerCallbackQuery")[0].json["text"]


# ---- /list, /edit -------------------------------------------------------------------------------
def test_list_and_edit_without_a_name_open_the_watches_screen_as_a_new_message(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        tg.message(ADMIN, "/list")
        tg.message(ADMIN, "/edit")
        wait_until(lambda: len(texts(tg)) == 2)
    listed, edit = by_method(tg, "sendMessage")
    assert labels(listed) == labels(edit)
    assert "KA · Rennrad" in labels(edit) and not edits(tg)


def test_edit_with_a_name_opens_its_card_as_a_new_message(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.message(ADMIN, "/edit Rennrad")
        wait_until(lambda: bool(texts(tg)))
    [shown] = by_method(tg, "sendMessage")
    assert shown.text.startswith("Kleinanzeigen Watch 'Rennrad'")
    assert "Pause" in labels(shown)


def test_edit_with_yaml_still_saves_the_watch(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=Sources()):
        tg.message(ADMIN, "/edit tv\nname: tv\ntypes: [deal, voucher]\n")
        wait_until(lambda: bool(texts(tg)))
    assert texts(tg)[0].startswith("Changed 'tv'")


def test_the_yaml_of_a_watch_round_trips_shipping(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=Sources()):
        tg.message(ADMIN, "/edit Rennrad\nname: Rennrad\nterm: rennrad\nshipping: shippable\n")
        wait_until(lambda: bool(texts(tg)))
        tg.message(ADMIN, "/export")
        wait_until(lambda: len(by_method(tg, "sendDocument")) == 1)
    assert texts(tg)[0].startswith("Changed 'Rennrad'")
    assert "shipping: shippable" in by_method(tg, "sendDocument")[0].files["document"].decode()


# ---- Telegram's command list --------------------------------------------------------------------
EXPECTED_ORDER = ["menu", "list", "add", "edit", "chats", "addchat", "settings", "hearted",
                  "import", "export", "cancel", "help"]


def command_requests(tg: FakeTelegram, method: str) -> list[TgRequest]:
    return by_method(tg, method)


def test_the_command_list_is_registered_for_the_admin_chat_only_in_the_spec_order(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        wait_until(lambda: bool(command_requests(tg, "setMyCommands")))
    [registered] = command_requests(tg, "setMyCommands")
    assert registered.json is not None
    assert registered.json["scope"] == {"type": "chat", "chat_id": ADMIN}
    commands = registered.json["commands"]
    assert [c["command"] for c in commands] == EXPECTED_ORDER
    assert all(1 <= len(c["description"]) <= 256 for c in commands)


def test_no_admin_chat_registers_no_commands_and_a_claim_registers_the_new_chat_and_drops_the_old(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    new = 4242
    caplog.set_level(logging.WARNING)
    with Running([], tg, db):
        wait_until(lambda: bool(command_requests(tg, "setMyCommands")))
        tg.message(new, "/start", first_name="Alice")
        code = _requested_code(caplog)
        tg.message(new, f"/claim {code}")
        wait_until(lambda: bool(command_requests(tg, "deleteMyCommands")))
    sets = command_requests(tg, "setMyCommands")
    assert [r.json["scope"]["chat_id"] for r in sets if r.json] == [ADMIN, new]
    [dropped] = command_requests(tg, "deleteMyCommands")
    assert dropped.json == {"scope": {"type": "chat", "chat_id": ADMIN}}


def test_a_fresh_install_registers_its_commands_when_the_first_chat_claims(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    new = 4242
    caplog.set_level(logging.WARNING)
    with Running([], tg, db, admin=None):
        wait_until(lambda: any("Setup: send /claim" in r.getMessage() for r in caplog.records))
        assert not command_requests(tg, "setMyCommands")
        [record] = [r for r in caplog.records if "Setup: send /claim" in r.getMessage()]
        match = re.search(r"/claim (\S+) to", record.getMessage())
        assert match
        tg.message(new, f"/claim {match.group(1)}")
        wait_until(lambda: bool(command_requests(tg, "setMyCommands")))
    [registered] = command_requests(tg, "setMyCommands")
    assert registered.json is not None and registered.json["scope"]["chat_id"] == new
    assert not command_requests(tg, "deleteMyCommands")


def test_a_failing_command_registration_does_not_stop_the_bot(tg: FakeTelegram, db: Path):
    import httpx

    def script(req: TgRequest, n: int) -> Any:
        if req.method == "setMyCommands":
            return httpx.Response(400, json={"ok": False, "description": "bad"})
        return None

    tg.tg_script = script
    with Running([], tg, db):
        tg.message(ADMIN, "/menu")
        wait_until(lambda: bool(texts(tg)))


def test_cancel_has_nothing_to_cancel_yet(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.message(ADMIN, "/cancel")
        wait_until(lambda: bool(texts(tg)))
    assert "Nothing" in texts(tg)[0]


def _requested_code(caplog: pytest.LogCaptureFixture) -> str:
    wait_until(lambda: any(r.getMessage().startswith("Setup: chat") for r in caplog.records))
    [record] = [r for r in caplog.records if r.getMessage().startswith("Setup: chat")]
    match = re.search(r"/claim (\S+) there", record.getMessage())
    assert match, record.getMessage()
    return match.group(1)
