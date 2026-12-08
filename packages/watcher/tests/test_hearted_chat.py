"""The Hearted chat setting (spec decision 3): chosen among Known chats whose check passed and that
also have the delete right and allow ❤ and 💩; set and unset from the Menu (Settings) and with
`/hearted`; a warning when it loses its rights; Forget and Ignore refuse it. Nothing is posted to it."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
import sqlite3
from contextlib import closing

from ka_crawler.store import Store as KaStore
from tgpost import ChatCheck, PostStore
from tgpost.check import CHECK_VERSION
from tgpost.testing import FakeTelegram

from watcher.adminchat import encode_callback
from watcher.menu import HEARTED, HEARTED_SET, HEARTED_UNSET, menu_button
from watcher.source import Backfill
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import KA, by_method, texts
from .test_live import Sources
from .test_chats import CH, CH2, FULL, GR, edit_text, edits, known, ready_report, settle
from .test_menu import data_of, labels
from .test_orchestrator import ADMIN, Running

HEART = {"type": "emoji", "emoji": "❤"}
BROKEN = {"type": "emoji", "emoji": "💩"}


@pytest.fixture
def tg() -> FakeTelegram:
    fake = FakeTelegram()
    fake.add_channel(CH, GR, title="News", discussion_title="News chat")
    return fake


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "state.db"


def stored(db: Path) -> int | None:
    with WatchStore(db) as store:
        chat = store.hearted_chat()
        return chat.chat_id if chat else None


# ---- the extra rights check ---------------------------------------------------------------------
def test_a_channel_without_the_delete_right_is_not_usable_as_the_hearted_chat(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        tg.my_chat_member(CH, "administrator", can_post_messages=True, can_edit_messages=True)
        wait_until(lambda: bool(texts(tg)))
    [report] = by_method(tg, "sendMessage")
    assert "Ready: the bot can post here." in report.text  # still a usable Known chat
    assert "Can't be the Hearted chat yet" in report.text and "Delete messages" in report.text
    chat = known(db, CH)
    assert chat is not None and chat.usable and not chat.hearted_usable


@pytest.mark.parametrize("allowed, named", [
    ([HEART], "💩"), ([BROKEN], "❤"), ([], "❤ and 💩"),
    ([{"type": "custom_emoji", "custom_emoji_id": "1"}], "❤ and 💩"),
])
def test_a_chat_that_does_not_allow_both_reactions_says_which_is_missing(
    tg: FakeTelegram, db: Path, allowed: list[dict[str, str]], named: str
):
    tg.chats[CH]["available_reactions"] = allowed
    with Running([], tg, db):
        ready_report(tg)
    [report] = by_method(tg, "sendMessage")
    assert "Can't be the Hearted chat yet" in report.text
    assert f"{named} " in report.text and "not allowed as a reaction" in report.text
    assert "Delete messages" not in report.text.split("Can't be the Hearted chat")[1]


@pytest.mark.parametrize("chats_reactions", [
    None,  # absent: every reaction is allowed
    [HEART, BROKEN, {"type": "emoji", "emoji": "👍"}],
    [{"type": "emoji", "emoji": "❤️"}, BROKEN],  # a client adds the variation selector
])
def test_allowed_reactions_pass(tg: FakeTelegram, db: Path, chats_reactions: object):
    if chats_reactions is not None:
        tg.chats[CH]["available_reactions"] = chats_reactions
    with Running([], tg, db):
        ready_report(tg)
    [report] = by_method(tg, "sendMessage")
    assert "Hearted chat" not in report.text
    chat = known(db, CH)
    assert chat is not None and chat.hearted_usable


def test_a_group_needs_an_administrator_with_the_delete_right(tg: FakeTelegram, db: Path):
    tg.chats[-555] = {"id": -555, "type": "supergroup", "title": "Family"}
    with Running([], tg, db):
        tg.my_chat_member(-555, "administrator")
        wait_until(lambda: bool(texts(tg)))
        tg.my_chat_member(-555, "administrator", old_status="administrator",
                          can_delete_messages=True)
        wait_until(lambda: bool(edits(tg)))
    assert "Can't be the Hearted chat yet" in texts(tg)[0]
    assert "Hearted chat" not in edit_text(edits(tg)[0])


def test_a_check_stored_before_the_hearted_checks_asks_for_a_new_check():
    old = ChatCheck("1", "channel", "x").to_dict()
    del old["hearted_problems"]
    check = ChatCheck.from_dict(old)
    assert check.ok and not check.hearted_ok and "checked before" in check.hearted_problems[0]


def test_a_check_keeps_its_version_and_one_stored_without_it_is_version_1():
    check = ChatCheck("1", "channel", "x")
    assert check.to_dict()["version"] == CHECK_VERSION and not check.stale
    assert ChatCheck.from_dict(check.to_dict()) == check
    old = check.to_dict()
    del old["version"]
    assert ChatCheck.from_dict(old).version == 1 and ChatCheck.from_dict(old).stale


# ---- /hearted -------------------------------------------------------------------------------------
def test_hearted_sets_the_chat_by_id_and_shows_it_with_its_discussion_group(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db) as run:
        ready_report(tg)
        tg.message(ADMIN, f"/hearted {CH}")
        wait_until(lambda: len(texts(tg)) == 2)
        assert run.orchestrator.hearted_chat() is not None
        hearted = run.orchestrator.hearted_chat()
    assert 'Hearted chat set to "News"' in texts(tg)[1]
    assert hearted is not None and (hearted.chat_id, hearted.linked_id) == (CH, GR)
    assert stored(db) == CH
    with WatchStore(db) as store:
        assert store.known_chat(CH).remembered  # type: ignore[union-attr]
        assert store.default_chat_id() is None  # the default chat is its own setting
    [report_edit] = edits(tg)  # the report now says so
    assert "This is the Hearted chat." in edit_text(report_edit)
    assert [r for r in tg.sent if r.method not in ("sendMessage", "editMessageText",
                                                   "setMyCommands")] == []


def test_the_sources_read_the_hearted_chat_from_their_context(tg: FakeTelegram, db: Path):
    with Running([], tg, db) as run:
        ready_report(tg)
        read = run.orchestrator._hearted_chat_id
        assert read() is None
        tg.message(ADMIN, f"/hearted {CH}")
        wait_until(lambda: len(texts(tg)) == 2)
        assert read() == CH  # fresh at each read: a change reaches a running Source
        tg.message(ADMIN, "/hearted off")
        wait_until(lambda: len(texts(tg)) == 3)
        assert read() is None


def test_hearted_by_title_and_off_unsets_it(tg: FakeTelegram, db: Path):
    with Running([], tg, db) as run:
        ready_report(tg)
        tg.message(ADMIN, "/hearted news")
        wait_until(lambda: len(texts(tg)) == 2)
        assert stored(db) == CH
        tg.message(ADMIN, "/hearted off")
        wait_until(lambda: len(texts(tg)) == 3)
        assert run.orchestrator.hearted_chat() is None
        tg.message(ADMIN, "/hearted off")
        wait_until(lambda: len(texts(tg)) == 4)
    assert stored(db) is None
    assert "unset" in texts(tg)[2] and "No Hearted chat is set" in texts(tg)[3]
    assert "This is the Hearted chat" not in edit_text(edits(tg)[-1])


def test_hearted_refuses_a_chat_without_the_rights_and_says_why(tg: FakeTelegram, db: Path):
    tg.chats[CH]["available_reactions"] = [HEART]
    with Running([], tg, db):
        ready_report(tg)
        tg.message(ADMIN, f"/hearted {CH}")
        wait_until(lambda: len(texts(tg)) == 2)
        tg.message(ADMIN, "/hearted nowhere")
        wait_until(lambda: len(texts(tg)) == 3)
    assert "Not changed" in texts(tg)[1] and "💩" in texts(tg)[1]
    assert "don't know a chat" in texts(tg)[2]
    assert stored(db) is None


def test_hearted_refuses_an_unusable_chat(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.my_chat_member(CH, "administrator", can_post_messages=False)
        wait_until(lambda: bool(texts(tg)))
        tg.message(ADMIN, f"/hearted {CH}")
        wait_until(lambda: len(texts(tg)) == 2)
    assert "Not changed" in texts(tg)[1] and "not usable" in texts(tg)[1]
    assert stored(db) is None


def test_changing_the_hearted_chat_refreshes_both_reports(tg: FakeTelegram, db: Path):
    tg.add_channel(CH2, None, title="Deals")
    with Running([], tg, db):
        ready_report(tg)
        tg.my_chat_member(CH2, "administrator", **FULL)
        wait_until(lambda: len(texts(tg)) == 2)
        tg.message(ADMIN, f"/hearted {CH}")
        wait_until(lambda: len(texts(tg)) == 3)
        tg.message(ADMIN, f"/hearted {CH2}")
        wait_until(lambda: len(texts(tg)) == 4)
        wait_until(lambda: len(edits(tg)) == 3)
    assert stored(db) == CH2
    assert "This is the Hearted chat" not in edit_text(edits(tg)[-2])  # News: no longer
    assert "This is the Hearted chat" in edit_text(edits(tg)[-1])  # Deals


# ---- the Menu -------------------------------------------------------------------------------------
def test_the_settings_screen_offers_the_hearted_chat_screen_with_candidates(
    tg: FakeTelegram, db: Path
):
    tg.add_channel(CH2, None, title="Deals")
    tg.chats[CH2]["available_reactions"] = []
    with Running([], tg, db):
        ready_report(tg)
        tg.my_chat_member(CH2, "administrator", **FULL)
        wait_until(lambda: len(texts(tg)) == 2)
        tg.message(ADMIN, "/hearted")
        wait_until(lambda: len(texts(tg)) == 3)
    [screen] = [r for r in by_method(tg, "sendMessage")][2:]
    assert "not set" in screen.text
    assert labels(screen) == ["News", "⬅ Back", "🏠 Menu"]  # Deals cannot be chosen
    assert '"Deals" can\'t be it yet' in screen.text and "❤ and 💩" in screen.text


def test_choosing_and_unsetting_from_the_menu_shows_the_current_choice(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        ready_report(tg)
        tg.press(ADMIN, menu_button("settings"), query_id="a", message_id=8000)
        wait_until(lambda: len(edits(tg)) == 1)
        tg.press(ADMIN, data_of(edits(tg)[0], "Hearted chat"), query_id="b", message_id=8000)
        wait_until(lambda: len(edits(tg)) == 2)
        assert data_of(edits(tg)[1], "News") == menu_button(HEARTED_SET, str(CH))
        tg.press(ADMIN, menu_button(HEARTED_SET, str(CH)), query_id="c", message_id=8000)
        wait_until(lambda: stored(db) == CH and len(edits(tg)) >= 4)
        shown = [e for e in edits(tg) if e.json and e.json["message_id"] == 8000][-1]
        assert 'Hearted chat set to "News"' in edit_text(shown)
        assert "Hearted chat: " in edit_text(shown) and "News" in edit_text(shown)
        assert labels(shown) == ["Unset", "⬅ Back", "🏠 Menu"]
        tg.press(ADMIN, menu_button(HEARTED_UNSET), query_id="d", message_id=8000)
        wait_until(lambda: stored(db) is None)
        wait_until(lambda: "unset" in edit_text(
            [e for e in edits(tg) if e.json and e.json["message_id"] == 8000][-1]))


def test_a_stale_menu_button_for_a_chat_that_lost_its_rights_is_refused_with_the_reason(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        ready_report(tg)
        tg.my_chat_member(CH, "administrator", old_status="administrator",
                          can_post_messages=True, can_edit_messages=True)
        wait_until(lambda: bool(edits(tg)))
        tg.press(ADMIN, menu_button(HEARTED_SET, str(CH)), query_id="x", message_id=8000)
        wait_until(lambda: len(edits(tg)) >= 2)  # the refusal is the note of the Hearted screen
    assert "can't be the Hearted chat" in edit_text(edits(tg)[-1])
    assert "Delete messages" in edit_text(edits(tg)[-1])
    assert stored(db) is None


# ---- in use ---------------------------------------------------------------------------------------
def test_the_hearted_chat_losing_the_delete_right_warns_the_admin_chat_once(
    tg: FakeTelegram, db: Path
):
    with WatchStore(db) as store:
        store.set_chat_setting("hearted_chat_id", CH)
    with Running([], tg, db):
        ready_report(tg)
        tg.my_chat_member(CH, "administrator", old_status="administrator",
                          can_post_messages=True, can_edit_messages=True)
        wait_until(lambda: len(texts(tg)) == 2)
        tg.my_chat_member(CH, "administrator", old_status="administrator",
                          can_post_messages=True)
        settle(tg)
    warning = texts(tg)[1]
    assert warning.startswith("Lost rights in News:") and "the Hearted chat" in warning
    assert "Delete messages" in warning
    assert len(texts(tg)) == 2  # still failing: not warned again


def test_the_hearted_chat_leaving_warns_like_any_chat_in_use(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.set_chat_setting("hearted_chat_id", CH)
    with Running([], tg, db):
        ready_report(tg)
        tg.my_chat_member(CH, "kicked", old_status="administrator")
        wait_until(lambda: len(texts(tg)) == 2)
    assert texts(tg)[1].startswith("Removed from News:") and "the Hearted chat" in texts(tg)[1]


def test_a_chat_that_is_not_the_hearted_chat_losing_the_delete_right_is_not_warned_about(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        ready_report(tg)
        tg.my_chat_member(CH, "administrator", old_status="administrator",
                          can_post_messages=True, can_edit_messages=True)
        wait_until(lambda: bool(edits(tg)))
        settle(tg)
    assert len(texts(tg)) == 1


def test_forgetting_or_leaving_the_hearted_chat_is_refused_while_it_is_set(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        ready_report(tg)
        tg.message(ADMIN, f"/hearted {CH}")
        wait_until(lambda: len(texts(tg)) == 2)
        for verb in ("chatforget", "chatign", "chatleave"):
            before = len(texts(tg))
            tg.press(ADMIN, encode_callback(verb, str(CH)), message_id=501)
            wait_until(lambda: len(texts(tg)) == before + 1)
            assert "the Hearted chat" in texts(tg)[-1]
        tg.message(ADMIN, "/hearted off")
        wait_until(lambda: "unset" in texts(tg)[-1])
        tg.press(ADMIN, encode_callback("chatforget", str(CH)), message_id=501)
        wait_until(lambda: known(db, CH) is None)
    assert known(db, CH) is None
    assert tg.left == []


# ---- the backfill: what is already Hearted is copied ----------------------------------------------
def seed_hearted(db: Path, n: int) -> None:
    """`n` Kleinanzeigen listings that are Hearted (followed)."""
    with closing(KaStore(db)) as store:
        store.mark_seeded("rad")
        for i in range(n):
            store.save("rad", str(i + 1), teaser_hash="x", desc_hash=None, matched=True,
                       notified=True)
            store.set_watched(str(i + 1), True)


def test_setting_the_chat_says_how_many_hearted_items_will_be_copied(tg: FakeTelegram, db: Path):
    seed_hearted(db, 3)
    with Running([], tg, db):
        ready_report(tg)
        tg.message(ADMIN, f"/hearted {CH}")
        wait_until(lambda: len(texts(tg)) == 2)
    assert "3 Hearted items are being copied into it" in texts(tg)[1]


def test_one_item_and_none_are_worded_for_themselves(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        ready_report(tg)
        tg.message(ADMIN, f"/hearted {CH}")
        wait_until(lambda: len(texts(tg)) == 2)
    assert "No Hearted items to copy yet" in texts(tg)[1]
    seed_hearted(db, 1)
    with WatchStore(db) as store:
        store.set_chat_setting("hearted_chat_id", None)
    with Running([], tg, db):
        tg.message(ADMIN, f"/hearted {CH}")
        wait_until(lambda: len(texts(tg)) == 3)
    assert "1 Hearted item is being copied into it" in texts(tg)[2]


def test_changing_the_chat_counts_the_items_without_a_copy_there_and_names_the_old_copies(
    tg: FakeTelegram, db: Path
):
    tg.add_channel(CH2, None, title="Deals")
    seed_hearted(db, 2)
    con = sqlite3.connect(db)
    PostStore(con)  # creates the tables
    con.execute(  # item 1 has a copy in the new chat already (it is finished from there)
        "INSERT INTO hearted_copies (source, item_id, chat_id, watches, marked, done, stopped) "
        "VALUES ('kleinanzeigen', '1', ?, '[\"rad\"]', '[]', 1, 0)", (CH2,))
    con.commit()
    con.close()
    with Running([], tg, db):
        ready_report(tg)
        tg.my_chat_member(CH2, "administrator", **FULL)
        wait_until(lambda: len(texts(tg)) == 2)
        tg.message(ADMIN, f"/hearted {CH}")
        wait_until(lambda: len(texts(tg)) == 3)
        tg.message(ADMIN, f"/hearted {CH2}")
        wait_until(lambda: len(texts(tg)) == 4)
    assert "2 Hearted items are being copied" in texts(tg)[2]
    assert "1 Hearted item is being copied" in texts(tg)[3]
    assert "former Hearted chat stay as they are" in texts(tg)[3]


def test_the_menu_answer_says_it_too_and_unsetting_says_where_notices_go(
    tg: FakeTelegram, db: Path
):
    seed_hearted(db, 2)
    with Running([], tg, db):
        ready_report(tg)
        tg.press(ADMIN, menu_button(HEARTED_SET, str(CH)), query_id="a", message_id=8000)
        wait_until(lambda: stored(db) == CH and len(edits(tg)) >= 2)
        shown = [e for e in edits(tg) if e.json and e.json["message_id"] == 8000][-1]
        assert "2 Hearted items are being copied" in edit_text(shown)
        tg.press(ADMIN, menu_button(HEARTED_UNSET), query_id="b", message_id=8000)
        wait_until(lambda: stored(db) is None)
        wait_until(lambda: "reply to the original Posts" in edit_text(
            [e for e in edits(tg) if e.json and e.json["message_id"] == 8000][-1]))


def test_setting_the_chat_tells_a_running_source_to_copy_now(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.import_sections({"kleinanzeigen": KA})
    src = FakeSource("kleinanzeigen")
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        ready_report(tg)
        wait_until(lambda: src.polls >= 1)
        tg.message(ADMIN, f"/hearted {CH}")
        wait_until(lambda: any(Backfill() in changes for _, changes in src.applied))
        run.orchestrator.ready.wait(5)


# ---- a channel's discussion group stands for its channel ----------------------------------------------
def channel_admin(tg: FakeTelegram, chat: int = CH, **rights: bool) -> None:
    """The bot is an administrator of `chat` (the channel is not reported: it is not a Known chat)."""
    tg.members[chat] = {"status": "administrator", **(rights or FULL)}


def group_report(tg: FakeTelegram) -> None:
    tg.my_chat_member(GR, "administrator", can_delete_messages=True)
    wait_until(lambda: bool(texts(tg)))


def test_a_check_records_the_channel_a_group_is_the_discussion_group_of(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        group_report(tg)
    group = known(db, GR)
    assert group is not None and group.check.channel_id == CH and group.check.linked_id is None
    assert "Discussion group" not in texts(tg)[0]  # that line is for a channel
    assert group.check.to_dict()["channel_id"] == CH
    assert ChatCheck.from_dict(group.check.to_dict()) == group.check


def test_a_check_stored_before_the_channel_was_recorded_still_loads():
    old = ChatCheck("1", "supergroup", "x", channel_id=5).to_dict()
    del old["channel_id"]
    assert ChatCheck.from_dict(old).channel_id is None


def test_choosing_a_discussion_group_with_hearted_sets_its_channel(tg: FakeTelegram, db: Path):
    channel_admin(tg)  # the channel is not a Known chat yet: it is checked and reported now
    with Running([], tg, db) as run:
        group_report(tg)
        tg.message(ADMIN, f"/hearted {GR}")
        wait_until(lambda: any("Hearted chat set" in t for t in texts(tg)))
        hearted = run.orchestrator.hearted_chat()
    answer = [t for t in texts(tg) if "Hearted chat set" in t][0]
    assert 'discussion group of the channel "News"' in answer and "as a comment" in answer
    assert stored(db) == CH and hearted is not None and (hearted.chat_id, hearted.linked_id) == (CH, GR)
    channel = known(db, CH)
    assert channel is not None and channel.remembered
    assert any('Channel "News"' in t for t in texts(tg))  # reported as a Known chat


def test_choosing_a_discussion_group_with_the_menu_sets_its_channel(tg: FakeTelegram, db: Path):
    channel_admin(tg)
    with Running([], tg, db):
        group_report(tg)
        tg.press(ADMIN, menu_button(HEARTED_SET, str(GR)), query_id="a", message_id=8000)
        wait_until(lambda: stored(db) == CH and any(
            e.json and e.json["message_id"] == 8000 for e in edits(tg)))
        shown = [e for e in edits(tg) if e.json and e.json["message_id"] == 8000][-1]
    assert 'channel "News"' in edit_text(shown) and "Hearted chat: News" in edit_text(shown)


def test_the_hearted_screen_lists_a_known_channel_once_and_an_unknown_one_by_its_group(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        group_report(tg)
        tg.message(ADMIN, "/hearted")
        wait_until(lambda: len(texts(tg)) == 2)
        [unknown_channel] = by_method(tg, "sendMessage")[1:]
        assert labels(unknown_channel) == ['Channel of "News chat"', "⬅ Back", "🏠 Menu"]
        assert data_of(unknown_channel, 'Channel of "News chat"') == menu_button(
            HEARTED_SET, str(GR))
        tg.my_chat_member(CH, "administrator", **FULL)
        wait_until(lambda: len(texts(tg)) == 3)
        tg.message(ADMIN, "/hearted")
        wait_until(lambda: len(texts(tg)) == 4)
    assert labels(by_method(tg, "sendMessage")[-1]) == ["News", "⬅ Back", "🏠 Menu"]  # not the group too


@pytest.mark.parametrize("via", ["command", "menu"])
def test_a_channel_that_fails_the_hearted_checks_is_refused_with_its_reason(
    tg: FakeTelegram, db: Path, via: str
):
    channel_admin(tg, can_post_messages=True, can_edit_messages=True)  # no delete right
    with Running([], tg, db):
        group_report(tg)
        if via == "command":
            tg.message(ADMIN, f"/hearted {GR}")
        else:
            tg.press(ADMIN, menu_button(HEARTED_SET, str(GR)), query_id="a", message_id=8000)
        wait_until(lambda: any("can't be the Hearted chat" in t for t in texts(tg) + [edit_text(e) for e in edits(tg)]))
    refusal = [t for t in texts(tg) + [edit_text(e) for e in edits(tg)] if "can't be the Hearted chat" in t][0]
    assert 'the channel "News"' in refusal and "Delete messages" in refusal
    assert stored(db) is None


def test_a_channel_the_bot_is_not_in_refuses_the_group(tg: FakeTelegram, db: Path):
    tg.members[CH] = {"status": "left"}
    with Running([], tg, db):
        group_report(tg)
        tg.message(ADMIN, f"/hearted {GR}")
        wait_until(lambda: any("Not changed" in t for t in texts(tg)))
    assert stored(db) is None


def test_a_stored_hearted_group_moves_to_its_channel_at_start_and_copies(
    tg: FakeTelegram, db: Path
):
    channel_admin(tg)
    with WatchStore(db) as store:
        store.import_sections({"kleinanzeigen": KA})
        store.save_known_chat(GR, ChatCheck(GR, "supergroup", "News chat", "administrator",
                                            (("Send messages", True),)))  # no channel_id: old
        store.set_chat_setting("hearted_chat_id", GR)
    src = FakeSource("kleinanzeigen")
    with Running([src], tg, db, source_builder=Sources()):  # type: ignore[list-item]
        wait_until(lambda: any("it is now its channel" in t for t in texts(tg)))
        wait_until(lambda: any(Backfill() in changes for _, changes in src.applied))
    assert stored(db) == CH
    [notice] = [t for t in texts(tg) if "it is now its channel" in t]
    assert '"News chat"' in notice and '"News"' in notice and "comment" in notice
    chat = known(db, GR)
    assert chat is not None and chat.check.channel_id == CH  # re-checked at start


def test_a_stored_hearted_group_stays_and_the_admin_chat_is_warned_when_the_channel_cannot(
    tg: FakeTelegram, db: Path
):
    channel_admin(tg, can_post_messages=True)  # no delete right
    with WatchStore(db) as store:
        store.set_chat_setting("hearted_chat_id", GR)
        store.save_known_chat(GR, ChatCheck(GR, "supergroup", "News chat", "administrator",
                                            (("Send messages", True),)))
    with Running([], tg, db):
        wait_until(lambda: any("discussion group of a channel" in t for t in texts(tg)))
    warning = [t for t in texts(tg) if "discussion group of a channel" in t][0]
    assert "Delete messages" in warning
    assert stored(db) == GR


def test_a_hearted_chat_that_is_not_a_discussion_group_is_left_alone_at_start(
    tg: FakeTelegram, db: Path
):
    tg.add_channel(CH2, None, title="Deals")
    with WatchStore(db) as store:
        store.set_chat_setting("hearted_chat_id", CH2)
    with Running([], tg, db):
        wait_until(lambda: bool(texts(tg)))
    assert stored(db) == CH2 and not any("now its channel" in t for t in texts(tg))


# ---- a check made by an older version is redone at start ----------------------------------------------
OLD_HEARTED = ("❤️ and 💔 are not allowed as a reaction here; allow all reactions, or at least "
               "❤️ and 💔.",)


def store_old_check(db: Path, version: int) -> None:
    """The News channel's stored check as an older bot made it: it wants 💔."""
    with WatchStore(db) as store:
        chat = store.known_chat(CH)
        assert chat is not None
        store.save_known_chat(CH, replace(
            chat.check, hearted_problems=OLD_HEARTED, version=version))


def test_a_check_from_an_older_version_is_redone_at_start_and_the_chat_can_be_chosen(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        ready_report(tg)
    store_old_check(db, 1)
    chat = known(db, CH)
    assert chat is not None and chat.check.stale and not chat.hearted_usable
    with Running([], tg, db):
        wait_until(lambda: bool(edits(tg)))
        tg.message(ADMIN, "/hearted")
        wait_until(lambda: len(texts(tg)) == 2)
    chat = known(db, CH)
    assert chat is not None and not chat.check.stale and chat.hearted_usable
    assert "💔" not in edit_text(edits(tg)[0])
    assert "News" in labels(by_method(tg, "sendMessage")[-1])
    assert "💔" not in texts(tg)[-1]


def test_a_check_of_the_current_version_is_not_redone_at_start(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        ready_report(tg)
    store_old_check(db, CHECK_VERSION)
    before = len(by_method(tg, "getChat"))
    with Running([], tg, db):
        pass
    assert len(by_method(tg, "getChat")) == before and not edits(tg)
    chat = known(db, CH)
    assert chat is not None and chat.check.hearted_problems == OLD_HEARTED
