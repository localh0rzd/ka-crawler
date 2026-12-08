"""Reply prompts and single-value fields of the Menu (spec decisions 4, 5, 6, 9, 10): a button asks
for text, the reply to the prompt (or a plain message in a private Admin chat) saves it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tgpost.testing import FakeTelegram, TgRequest

from watcher.adminchat import EXPIRED
from watcher.menu import menu_button
from watcher.source import Reseed
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import buttons, by_method
from .test_live import Sources
from .test_menu import KA, MD, seed, card, data_of, edits, labels
from .test_orchestrator import ADMIN, Running

GROUP = -100123
CARD_ID = 8000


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


def sent(tg: FakeTelegram) -> list[TgRequest]:
    return by_method(tg, "sendMessage")


def deleted(tg: FakeTelegram) -> list[int]:
    return [r.json["message_id"] for r in by_method(tg, "deleteMessage") if r.json]


def stored(db: Path, source: str, name: str) -> dict[str, Any]:
    with WatchStore(db) as store:
        return next(w for w in store.watches(source) if w["name"] == name)


def press_field(tg: FakeTelegram, chat: int, source: str, name: str, button: str) -> TgRequest:
    """Press `button` on the card of the Watch (message 8000); the prompt that is sent."""
    tg.press(chat, menu_button(*card(source, name)), query_id="c", message_id=CARD_ID)
    wait_until(lambda: len(edits(tg)) == 1)
    tg.press(chat, data_of(edits(tg)[-1], button), query_id="f", message_id=CARD_ID)
    wait_until(lambda: bool(sent(tg)))
    return sent(tg)[-1]


def prompt_id(prompt: TgRequest) -> int:
    assert prompt.result_id is not None
    return prompt.result_id


def running(tg: FakeTelegram, db: Path, *live: FakeSource, admin: int = ADMIN, **kwargs: Any) -> Running:
    return Running(list(live), tg, db, admin=admin, source_builder=Sources(), **kwargs)


# ---- asking and answering -----------------------------------------------------------------------
def test_a_prompt_names_the_field_and_its_value_and_has_a_cancel_button(tg: FakeTelegram, db: Path):
    with running(tg, db):
        prompt = press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Term")
    assert "new term for 'Rennrad'" in prompt.text and "rennrad" in prompt.text
    assert labels(prompt) == ["Cancel"]  # Term is required: no Clear


def test_a_reply_saves_the_value_and_sends_the_card_fresh_at_the_bottom(tg: FakeTelegram, db: Path):
    src = FakeSource("kleinanzeigen")
    with running(tg, db, src):
        prompt = press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Term")
        reply = tg.message(ADMIN, "gravel", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
        wait_until(lambda: len(deleted(tg)) == 3)
    assert stored(db, "kleinanzeigen", "Rennrad")["term"] == "gravel"
    fresh = sent(tg)[1]
    assert fresh.text.startswith("term changed; seeded again silently, nothing posted for what is "
                                 "online now.\n\nKleinanzeigen Watch 'Rennrad'")
    assert "Term: gravel" in fresh.text and "Name" in labels(fresh)
    assert set(deleted(tg)) == {prompt_id(prompt), CARD_ID, reply}  # prompt, old card, reply
    wait_until(lambda: bool(src.applied))
    assert src.applied[-1][1] == [Reseed("Rennrad")]


def test_the_match_screen_has_regex_and_prices_and_regex_saves_without_reseeding(
    tg: FakeTelegram, db: Path
):
    src = FakeSource("kleinanzeigen")
    with running(tg, db, src):
        tg.press(ADMIN, menu_button(*card("kleinanzeigen", "bare")), message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 1)
        tg.press(ADMIN, data_of(edits(tg)[0], "Match ▸"), message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 2)
        screen = edits(tg)[1]
        assert {"Regex", "Price min", "Price max", "⬅ Back"} <= set(labels(screen))
        tg.press(ADMIN, data_of(screen, "Regex"), message_id=CARD_ID)
        wait_until(lambda: bool(sent(tg)))
        prompt = sent(tg)[0]
        assert labels(prompt) == ["Clear", "Cancel"]
        tg.message(ADMIN, "bike|rad", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
    assert stored(db, "kleinanzeigen", "bare")["match"] == {"regex": "bike|rad"}
    assert sent(tg)[1].text.startswith("Regex changed.")
    assert src.applied[-1][1] == []  # no Reseed: only what is fetched reseeds


def test_min_temperature_is_a_number_on_the_mydealz_card(tg: FakeTelegram, db: Path):
    with running(tg, db):
        prompt = press_field(tg, ADMIN, "mydealz", "tv", "Min temperature")
        tg.message(ADMIN, "150,5", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
    assert stored(db, "mydealz", "tv")["min_temperature"] == 150.5
    assert "Min temperature: 150.5 °" in sent(tg)[1].text


def test_invalid_input_is_refused_with_the_error_and_a_new_prompt(tg: FakeTelegram, db: Path):
    with running(tg, db):
        tg.press(ADMIN, menu_button("wx", "kleinanzeigen", card("kleinanzeigen", "bare")[2]),
                 message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 1)
        tg.press(ADMIN, data_of(edits(tg)[0], "Regex"), message_id=CARD_ID)
        wait_until(lambda: len(sent(tg)) == 1)
        first = sent(tg)[0]
        tg.message(ADMIN, "(", reply_to=prompt_id(first))
        wait_until(lambda: len(sent(tg)) == 2)
    second = sent(tg)[1]
    assert second.text.startswith("Not changed: ") and "new regex for 'bare'" in second.text
    assert labels(second) == ["Clear", "Cancel"]
    assert "match" not in stored(db, "kleinanzeigen", "bare")
    # the card stays until a reply is accepted; the invalid reply is deleted with the old prompt
    assert prompt_id(first) in deleted(tg) and len(deleted(tg)) == 2


def test_a_negative_price_and_a_non_number_are_refused(tg: FakeTelegram, db: Path):
    with running(tg, db):
        tg.press(ADMIN, menu_button("wx", "mydealz", card("mydealz", "tv")[2]),
                 message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 1)
        tg.press(ADMIN, data_of(edits(tg)[0], "Price min"), message_id=CARD_ID)
        wait_until(lambda: len(sent(tg)) == 1)
        tg.message(ADMIN, "-5", reply_to=prompt_id(sent(tg)[0]))
        wait_until(lambda: len(sent(tg)) == 2)
        tg.message(ADMIN, "cheap", reply_to=prompt_id(sent(tg)[1]))
        wait_until(lambda: len(sent(tg)) == 3)
    assert sent(tg)[1].text.startswith("Not changed: ") and "-5" not in labels(sent(tg)[1])
    assert "'cheap' is not a number" in sent(tg)[2].text
    assert "match" not in stored(db, "mydealz", "tv")


def test_a_reply_to_an_unknown_prompt_says_it_expired(tg: FakeTelegram, db: Path):
    with running(tg, db):
        tg.message(ADMIN, "gravel", reply_to=4242)
        wait_until(lambda: bool(sent(tg)))
    assert sent(tg)[0].text.startswith(EXPIRED)  # Home, with the sentence as its note


def test_a_prompt_expires_after_an_hour(tg: FakeTelegram, db: Path):
    now = [1000.0]
    with running(tg, db, clock=lambda: now[0]):
        prompt = press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Term")
        now[0] += 3601
        tg.message(ADMIN, "gravel", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
    assert sent(tg)[1].text.startswith(EXPIRED)
    assert stored(db, "kleinanzeigen", "Rennrad")["term"] == "rennrad"


def test_cancel_drops_every_pending_prompt(tg: FakeTelegram, db: Path):
    with running(tg, db):
        prompt = press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Term")
        tg.message(ADMIN, "/cancel")
        wait_until(lambda: prompt_id(prompt) in deleted(tg))
        tg.message(ADMIN, "/cancel")
        wait_until(lambda: len(sent(tg)) == 2)
        tg.message(ADMIN, "gravel", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 3)
    assert sent(tg)[1].text == "Nothing is waiting for an answer."  # said only when idle
    assert sent(tg)[2].text.startswith(EXPIRED)
    assert stored(db, "kleinanzeigen", "Rennrad")["term"] == "rennrad"


def test_the_cancel_button_drops_that_prompt(tg: FakeTelegram, db: Path):
    with running(tg, db):
        prompt = press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Term")
        tg.press(ADMIN, data_of(prompt, "Cancel"), message_id=prompt_id(prompt), query_id="x")
        wait_until(lambda: prompt_id(prompt) in deleted(tg))
        assert CARD_ID not in deleted(tg)  # Cancel left the card alone
        tg.message(ADMIN, "gravel", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
    assert sent(tg)[1].text.startswith(EXPIRED)


# ---- plain messages -----------------------------------------------------------------------------
def test_a_plain_message_answers_the_newest_prompt_in_a_private_admin_chat(
    tg: FakeTelegram, db: Path
):
    with running(tg, db):
        tg.message(ADMIN, "just talking")  # nothing pending: ignored
        press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Term")
        tg.message(ADMIN, "gravel")
        wait_until(lambda: len(sent(tg)) == 2)
    assert stored(db, "kleinanzeigen", "Rennrad")["term"] == "gravel"
    assert len(sent(tg)) == 2


def test_a_plain_message_in_a_group_admin_chat_is_ignored_but_a_reply_from_any_member_counts(
    tg: FakeTelegram, db: Path
):
    with running(tg, db, admin=GROUP):
        prompt = press_field(tg, GROUP, "kleinanzeigen", "Rennrad", "Term")
        tg.message(GROUP, "gravel", user=5)  # not a reply: ignored
        tg.message(GROUP, "gravel", user=5, reply_to=prompt_id(prompt))  # another member
        wait_until(lambda: stored(db, "kleinanzeigen", "Rennrad")["term"] == "gravel")
        tg.message(GROUP, "other talk", user=5, reply_to=4242)  # expired: Home, with the note
        wait_until(lambda: any(r.text.startswith(EXPIRED) for r in sent(tg)))


# ---- Clear ----------------------------------------------------------------------------------------
def test_clear_removes_the_key_and_an_empty_block(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.upsert_watch("kleinanzeigen", {"name": "p", "term": "x",
                                             "match": {"price": {"max": 50}}})
    with running(tg, db):
        tg.press(ADMIN, menu_button("wx", "kleinanzeigen", card("kleinanzeigen", "p")[2]),
                 message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 1)
        tg.press(ADMIN, data_of(edits(tg)[0], "Price max"), message_id=CARD_ID)
        wait_until(lambda: len(sent(tg)) == 1)
        prompt = sent(tg)[0]
        tg.press(ADMIN, data_of(prompt, "Clear"), message_id=prompt_id(prompt), query_id="k")
        wait_until(lambda: len(sent(tg)) == 2)
        wait_until(lambda: len(deleted(tg)) == 2)
    assert "match" not in stored(db, "kleinanzeigen", "p")
    assert sent(tg)[1].text.startswith("Price max cleared.")
    assert set(deleted(tg)) == {prompt_id(prompt), CARD_ID}


# ---- Name -----------------------------------------------------------------------------------------
def test_name_renames_and_keeps_the_place(tg: FakeTelegram, db: Path):
    with running(tg, db):
        prompt = press_field(tg, ADMIN, "mydealz", "Kaffee", "Name")
        assert labels(prompt) == ["Cancel"]
        tg.message(ADMIN, "Espresso", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
    with WatchStore(db) as store:
        assert [w["name"] for w in store.watches("mydealz")] == ["Espresso", "tv"]
    assert sent(tg)[1].text.startswith("Renamed 'Kaffee' to 'Espresso'.")
    assert "mydealz Watch 'Espresso'" in sent(tg)[1].text


def test_name_refuses_a_duplicate_and_asks_again(tg: FakeTelegram, db: Path):
    with running(tg, db):
        prompt = press_field(tg, ADMIN, "mydealz", "Kaffee", "Name")
        tg.message(ADMIN, "tv", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
    assert "there is already a Watch 'tv'" in sent(tg)[1].text
    assert sent(tg)[1].text.startswith("Not changed: ")
    assert labels(sent(tg)[1]) == ["Cancel"]
    with WatchStore(db) as store:
        assert [w["name"] for w in store.watches("mydealz")] == ["Kaffee", "tv"]


def test_a_reply_for_a_watch_that_was_removed_meanwhile_says_so(tg: FakeTelegram, db: Path):
    with running(tg, db):
        prompt = press_field(tg, ADMIN, "kleinanzeigen", "bare", "Term")
        with WatchStore(db) as store:
            store.remove_watch("kleinanzeigen", "bare")
        tg.message(ADMIN, "gravel", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
    assert sent(tg)[1].text == "This Watch no longer exists."


# ---- leaving the screen a prompt came from ------------------------------------------------------
def test_back_from_the_card_deletes_the_prompt_and_a_plain_reply_is_no_answer(
    tg: FakeTelegram, db: Path
):
    with running(tg, db):
        prompt = press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Term")
        tg.press(ADMIN, data_of(edits(tg)[-1], "⬅ Watches"), query_id="b", message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 2)
        wait_until(lambda: prompt_id(prompt) in deleted(tg))
        tg.message(ADMIN, "gravel")
        tg.message(ADMIN, "/help")  # a command after it: the reply has been handled by then
        wait_until(lambda: len(sent(tg)) == 2)
    assert stored(db, "kleinanzeigen", "Rennrad")["term"] == "rennrad"


def test_a_command_that_opens_a_menu_deletes_the_prompt(tg: FakeTelegram, db: Path):
    with running(tg, db):
        prompt = press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Term")
        tg.message(ADMIN, "/list")
        wait_until(lambda: prompt_id(prompt) in deleted(tg))
        tg.message(ADMIN, "gravel")
        tg.message(ADMIN, "/help")
        wait_until(lambda: len(sent(tg)) == 3)
    assert stored(db, "kleinanzeigen", "Rennrad")["term"] == "rennrad"


def test_a_toggle_that_redraws_the_same_card_keeps_the_prompt(tg: FakeTelegram, db: Path):
    with running(tg, db):
        prompt = press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Term")
        tg.press(ADMIN, data_of(edits(tg)[-1], "✅ Private only"), query_id="t", message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 2)
        tg.message(ADMIN, "gravel", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
    assert stored(db, "kleinanzeigen", "Rennrad")["term"] == "gravel"


def test_asking_again_from_the_same_card_deletes_the_older_prompt(tg: FakeTelegram, db: Path):
    with running(tg, db):
        first = press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Term")
        tg.press(ADMIN, data_of(edits(tg)[-1], "Name"), query_id="n", message_id=CARD_ID)
        wait_until(lambda: len(sent(tg)) == 2)
        wait_until(lambda: prompt_id(first) in deleted(tg))
        tg.message(ADMIN, "gravel", reply_to=prompt_id(first))
        wait_until(lambda: len(sent(tg)) == 3)
    assert sent(tg)[2].text.startswith(EXPIRED)
    assert stored(db, "kleinanzeigen", "Rennrad")["term"] == "rennrad"


def test_cancel_deletes_the_prompt_and_nothing_else(tg: FakeTelegram, db: Path):
    with running(tg, db):
        prompt = press_field(tg, ADMIN, "kleinanzeigen", "Rennrad", "Term")
        tg.press(ADMIN, data_of(prompt, "Cancel"), query_id="x", message_id=prompt_id(prompt))
        wait_until(lambda: prompt_id(prompt) in deleted(tg))
    assert deleted(tg) == [prompt_id(prompt)]
