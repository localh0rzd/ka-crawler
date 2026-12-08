"""[Change chat] on a shown Watch, chat titles in /list and the shown Watch, and `@username` in
the YAML of /add, /edit and /import (spec decision 14), seen through the fake Telegram."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from tgpost.testing import FakeTelegram, TgRequest

from watcher.adminchat import TOAST_LIMIT, encode_callback, watch_token
from watcher.menu import menu_button
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_add_edit import ChatSources
from .test_admin import buttons, by_method, texts
from .test_chats import CH, CH2, FULL, GR, edits, with_watches
from .test_orchestrator import ADMIN, Running


@pytest.fixture
def tg() -> FakeTelegram:
    fake = FakeTelegram()
    fake.add_channel(CH, GR, title="News", discussion_title="News chat", username="newsflash")
    fake.add_channel(CH2, None, title="Deals")  # type: ignore[arg-type]
    return fake


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "state.db"


def known_chats(tg: FakeTelegram) -> None:
    """News is usable, Deals has no Post messages right."""
    tg.my_chat_member(CH, "administrator", **FULL)
    tg.my_chat_member(CH2, "administrator", can_post_messages=False)
    wait_until(lambda: len(texts(tg)) == 2)


def watch(db: Path, name: str = "tech") -> dict[str, Any]:
    with WatchStore(db) as store:
        [found] = [w for w in store.watches("mydealz") if w["name"] == name]
        return found


def change_button(source: str, name: str) -> str:
    return menu_button("ch", source, watch_token(name))


def cards(tg: FakeTelegram) -> list[TgRequest]:
    """The edits of the Menu message (not of the chat reports)."""
    return [e for e in edits(tg) if e.json is not None and e.json["message_id"] == 8000]


def show(tg: FakeTelegram, name: str = "tech") -> None:
    tg.press(ADMIN, menu_button("wc", "mydealz", watch_token(name)))


# ---- [Change chat] ------------------------------------------------------------------------------
def test_a_shown_watch_has_a_chat_button_in_the_delivery_row(tg: FakeTelegram, db: Path):
    with_watches(db, tech=None)
    with Running([], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        show(tg)
        wait_until(lambda: bool(edits(tg)))
    [shown] = edits(tg)
    assert ("Chat", change_button("mydealz", "tech")) in buttons(shown)
    assert shown.json is not None
    [row] = [r for r in shown.json["reply_markup"]["inline_keyboard"]
             if any(b["text"] == "Chat" for b in r)]
    assert any(b["text"].endswith("Backfill") for b in row)  # the Delivery row, not Actions


def test_change_chat_lists_only_usable_chats_by_title_plus_default(tg: FakeTelegram, db: Path):
    with_watches(db, tech=None)
    with Running([], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        known_chats(tg)
        tg.press(ADMIN, change_button("mydealz", "tech"))
        wait_until(lambda: bool(edits(tg)))
    asked = edits(tg)[-1]  # the Chat screen replaces the card in place
    assert [label for label, _ in buttons(asked)] == [
        "News", "✅ default", "⬅ Back", "🏠 Menu"]  # Deals is unusable; ✅ marks the current one
    assert "tech" in asked.text


def test_the_chat_screen_marks_the_current_chat_and_the_legacy_button_still_works(
    tg: FakeTelegram, db: Path
):
    with_watches(db, tech=CH)
    with Running([], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        known_chats(tg)
        tg.press(ADMIN, change_button("mydealz", "tech"))
        wait_until(lambda: bool(edits(tg)))
        tg.press(ADMIN, encode_callback("chgchat", "mydealz", watch_token("tech")))
        wait_until(lambda: len(texts(tg)) == 3)
    assert [label for label, _ in buttons(edits(tg)[-1])] == [
        "✅ News", "default", "⬅ Back", "🏠 Menu"]
    assert "Where should 'tech' post?" in texts(tg)[-1]


def test_choosing_a_chat_on_the_chat_screen_saves_and_shows_the_card_with_the_note(
    tg: FakeTelegram, db: Path
):
    with_watches(db, tech=None)
    src = FakeSource("mydealz")
    with Running([src], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        known_chats(tg)
        wait_until(lambda: src.polls >= 1)
        tg.press(ADMIN, menu_button("cq", "mydealz", watch_token("tech"), str(CH)))
        wait_until(lambda: bool(edits(tg)) and bool(src.applied))
        tg.press(ADMIN, menu_button("cq", "mydealz", watch_token("tech"), "-77"), query_id="bad")
        wait_until(lambda: len(by_method(tg, "answerCallbackQuery")) == 2)
    assert watch(db)["chat_id"] == CH
    [(_, changes)] = src.applied
    assert changes == []
    assert "'tech' now posts to" in edits(tg)[-1].text and "Chat: News" in edits(tg)[-1].text
    assert by_method(tg, "answerCallbackQuery")[-1].json == {
        "callback_query_id": "bad", "text": "That chat is not available (unknown or not usable)."}


def test_choosing_a_chat_moves_future_posts_without_reseed_or_repost(tg: FakeTelegram, db: Path):
    with_watches(db, tech=None, tv=7)
    src = FakeSource("mydealz")
    with Running([src], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        known_chats(tg)
        wait_until(lambda: src.polls >= 1)
        tg.press(ADMIN, encode_callback("setchat", "mydealz", watch_token("tech"), str(CH)))
        wait_until(lambda: len(texts(tg)) == 3 and bool(src.applied))
    assert watch(db)["chat_id"] == CH
    assert watch(db, "tv")["chat_id"] == 7
    [(section, changes)] = src.applied
    assert changes == []  # no Reseed: nothing is seeded again, nothing posted again
    assert {w["name"]: w.get("chat_id") for w in section["watches"]} == {"tech": CH, "tv": 7}
    reply = texts(tg)[-1]
    assert "'tech'" in reply and "News" in reply and "next cycle" in reply
    assert not [r for r in tg.sent if r.method in ("sendMessage", "editMessageText")
                and r.chat_id == CH]  # nothing was posted into the chat


def test_the_chat_check_runs_when_a_chat_is_chosen(tg: FakeTelegram, db: Path):
    with_watches(db, tech=None)
    with Running([], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        known_chats(tg)
        tg.members[CH] = {"status": "left"}  # the bot lost the chat since the report
        tg.press(ADMIN, encode_callback("setchat", "mydealz", watch_token("tech"), str(CH)))
        wait_until(lambda: len(texts(tg)) == 3)
    assert texts(tg)[-1].startswith("Not changed:")
    assert "chat_id" not in watch(db)


def test_a_long_refusal_on_the_chat_screen_is_cut_in_the_toast_and_sent_in_full(
    tg: FakeTelegram, db: Path
):
    with_watches(db, tech=None)
    with Running([], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        known_chats(tg)
        tg.members[CH] = {"status": "left"}  # the check fails with a long reason
        tg.press(ADMIN, menu_button("cq", "mydealz", watch_token("tech"), str(CH)))
        wait_until(lambda: bool(by_method(tg, "answerCallbackQuery")))
        wait_until(lambda: len(texts(tg)) == 3)
    toast = by_method(tg, "answerCallbackQuery")[-1].json["text"]  # type: ignore[index]
    full = texts(tg)[-1]
    assert full.startswith("Not changed:")
    assert len(full) > TOAST_LIMIT
    assert len(toast) == TOAST_LIMIT and toast.endswith("…")
    assert full.startswith(toast[:-1])
    assert "chat_id" not in watch(db)


def test_default_removes_the_chat_id(tg: FakeTelegram, db: Path):
    with_watches(db, tech=CH)
    src = FakeSource("mydealz")
    with Running([src], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        wait_until(lambda: src.polls >= 1)
        tg.press(ADMIN, encode_callback("setchat", "mydealz", watch_token("tech"), "default"))
        wait_until(lambda: bool(src.applied) and bool(texts(tg)))
    assert "chat_id" not in watch(db)
    [(section, changes)] = src.applied
    assert changes == [] and "chat_id" not in section["watches"][0]
    assert "default chat" in texts(tg)[-1]


def test_choosing_an_unusable_or_unknown_chat_or_a_gone_watch_changes_nothing(
    tg: FakeTelegram, db: Path
):
    with_watches(db, tech=None)
    with Running([], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        known_chats(tg)
        tg.press(ADMIN, encode_callback("setchat", "mydealz", watch_token("tech"), str(CH2)))
        tg.press(ADMIN, encode_callback("setchat", "mydealz", watch_token("tech"), "-77"))
        tg.press(ADMIN, encode_callback("setchat", "mydealz", watch_token("nope"), str(CH)))
        wait_until(lambda: len(texts(tg)) == 5)
    assert "chat_id" not in watch(db)


def test_choosing_the_chat_the_watch_already_has_changes_nothing(tg: FakeTelegram, db: Path):
    with_watches(db, tech=CH)
    with Running([], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        known_chats(tg)
        tg.press(ADMIN, encode_callback("setchat", "mydealz", watch_token("tech"), str(CH)))
        wait_until(lambda: len(texts(tg)) == 3)
    assert "Nothing changed" in texts(tg)[-1]


# ---- titles -------------------------------------------------------------------------------------
def test_the_card_shows_chat_titles_and_falls_back_to_the_id(
    tg: FakeTelegram, db: Path
):
    with_watches(db, tech=CH, tv=-555, plain=None)
    with Running([], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        known_chats(tg)
        show(tg)
        show(tg, "tv")
        wait_until(lambda: len(cards(tg)) == 2)
    shown_tech, shown_tv = cards(tg)
    assert "Chat: News" in shown_tech.text and "Chat: -555" in shown_tv.text


# ---- @username ----------------------------------------------------------------------------------
GPU = "name: gpu\nmatch:\n  any: [rtx]\n"


def test_add_resolves_a_username_and_stores_the_number(tg: FakeTelegram, db: Path):
    with_watches(db, tech=None)
    with Running([FakeSource("mydealz")], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        tg.message(ADMIN, f"/add mydealz\n{GPU}chat_id: '@NewsFlash'\n")
        wait_until(lambda: bool(texts(tg)))
    assert "Added 'gpu'" in texts(tg)[0] and f"chat {CH} OK" in texts(tg)[0]
    assert watch(db, "gpu")["chat_id"] == CH
    assert any(q.method == "getChat" and q.json == {"chat_id": "@NewsFlash"} for q in tg.queries)


def test_edit_resolves_a_username_and_does_not_reseed(tg: FakeTelegram, db: Path):
    with_watches(db, tech=None)
    src = FakeSource("mydealz")
    with Running([src], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        tg.message(ADMIN, "/edit tech\nname: tech\nchat_id: '@newsflash'\n")
        wait_until(lambda: bool(texts(tg)) and bool(src.applied))
    assert watch(db)["chat_id"] == CH
    assert src.applied[-1][1] == []


def test_import_resolves_usernames_and_export_stays_numeric(tg: FakeTelegram, db: Path):
    with_watches(db, tech=None)
    doc = "mydealz:\n  watches:\n    - name: tech\n      chat_id: '@newsflash'\n    - name: new\n"
    with Running([], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        tg.message(ADMIN, f"/import\n{doc}")
        wait_until(lambda: bool(texts(tg)))
        [ask] = by_method(tg, "sendMessage")
        [(_, yes)] = [b for b in buttons(ask) if b[0] == "Confirm"]
        tg.press(ADMIN, yes)
        wait_until(lambda: len(texts(tg)) == 2)
        tg.message(ADMIN, "/export")
        wait_until(lambda: bool(by_method(tg, "sendDocument")))
    assert watch(db)["chat_id"] == CH
    [export] = by_method(tg, "sendDocument")
    exported = yaml.safe_load(export.files["document"])
    assert exported["mydealz"]["watches"][0]["chat_id"] == CH


@pytest.mark.parametrize("message", [
    f"/add mydealz\n{GPU}chat_id: '@nosuchchannel'\n",
    "/edit tech\nname: tech\nchat_id: '@nosuchchannel'\n",
    "/import\nmydealz:\n  watches:\n    - name: tech\n      chat_id: '@nosuchchannel'\n",
])
def test_an_unknown_username_is_rejected_and_nothing_is_saved(
    tg: FakeTelegram, db: Path, message: str
):
    with_watches(db, tech=None)
    with WatchStore(db) as store:
        before = store.all_sections()
    src = FakeSource("mydealz")
    with Running([src], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        tg.message(ADMIN, message)
        wait_until(lambda: bool(texts(tg)))
    [reply] = texts(tg)
    assert reply.startswith("Not ") and "@nosuchchannel" in reply and "chat not found" in reply
    with WatchStore(db) as store:
        assert store.all_sections() == before
    assert src.applied == [] and not edits(tg)


def test_a_username_of_a_person_is_rejected(tg: FakeTelegram, db: Path):
    tg.chats[321] = {"id": 321, "type": "private", "first_name": "Ann", "username": "ann_x"}
    with_watches(db, tech=None)
    with Running([], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        tg.message(ADMIN, f"/add mydealz\n{GPU}chat_id: '@ann_x'\n")
        wait_until(lambda: bool(texts(tg)))
    assert texts(tg)[0].startswith("Not added:") and "channel or group" in texts(tg)[0]
    assert [w["name"] for w in WatchStore(db).watches("mydealz")] == ["tech"]


def test_a_resolved_username_still_gets_the_chat_check(tg: FakeTelegram, db: Path):
    tg.members[CH] = {"status": "left"}
    with_watches(db, tech=None)
    with Running([], tg, db, source_builder=ChatSources()):  # type: ignore[arg-type]
        tg.message(ADMIN, f"/add mydealz\n{GPU}chat_id: '@newsflash'\n")
        wait_until(lambda: bool(texts(tg)))
    assert texts(tg)[0].startswith("Not added:")
    assert [w["name"] for w in WatchStore(db).watches("mydealz")] == ["tech"]
