"""Known chats: the report the Admin chat gets from `my_chat_member` updates (ADR 0003, spec
decisions 9, 11, 12, 16), seen through a running Orchestrator and the fake Bot API."""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import pytest
from tgpost import ALLOWED_UPDATES
from tgpost.testing import FakeTelegram, TgRequest

from watcher.adminchat import encode_callback
from watcher.menu import menu_button
from watcher.chatreport import users_of
from watcher.testing import wait_until
from watcher.watchstore import WatchStore

from .test_admin import buttons, by_method, texts
from .test_claim import NEW, logged_code, settle
from .test_orchestrator import ADMIN, Running

CH = -1001000000001
GR = -1001000000002
CH2 = -1001000000003
FULL = {"can_post_messages": True, "can_edit_messages": True, "can_delete_messages": True}


@pytest.fixture
def tg() -> FakeTelegram:
    fake = FakeTelegram()
    fake.add_channel(CH, GR, title="News", discussion_title="News chat")
    return fake


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "state.db"


def edits(tg: FakeTelegram) -> list[TgRequest]:
    return by_method(tg, "editMessageText")


def edit_text(req: TgRequest) -> str:
    assert req.json is not None
    return str(req.json["text"])


def known(db: Path, chat: int):  # type: ignore[no-untyped-def]
    with WatchStore(db) as store:
        return store.known_chat(chat)


def with_watches(db: Path, **chats: int | None) -> None:
    """A mydealz Source with one Watch per keyword: its chat_id (None: no chat_id)."""
    watches = [{"name": name, **({"chat_id": chat} if chat is not None else {})}
               for name, chat in chats.items()]
    with WatchStore(db) as store:
        store.import_sections({"mydealz": {"interval": 90, "watches": watches}})


# ---- the report ---------------------------------------------------------------------------------
def test_a_channel_without_rights_is_reported_with_what_to_fix(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.my_chat_member(CH, "administrator", can_post_messages=False)
        wait_until(lambda: bool(texts(tg)))
    [report] = by_method(tg, "sendMessage")
    text = report.text
    assert report.chat_id == ADMIN
    assert 'Channel "News"' in text and "Bot: administrator" in text
    assert "Post messages: no" in text and "Edit messages: no" in text
    assert "Delete messages: no" in text
    assert 'Discussion group: "News chat"' in text and "Bot there: administrator" in text
    assert "Not usable yet" in text and "Post messages right" in text
    assert [label for label, _ in buttons(report)] == ["Ignore"]  # cannot be chosen yet
    chat = known(db, CH)
    assert chat is not None and not chat.usable and chat.report_message_id == 501


def test_granting_the_rights_edits_the_report_and_offers_the_buttons(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.my_chat_member(CH, "administrator", can_post_messages=False)
        wait_until(lambda: bool(texts(tg)))
        tg.my_chat_member(CH, "administrator", old_status="administrator", **FULL)
        wait_until(lambda: bool(edits(tg)))
    assert len(texts(tg)) == 1  # still the one message
    [edit] = edits(tg)
    assert edit.json is not None and edit.json["message_id"] == 501
    assert edit.chat_id == ADMIN
    text = edit_text(edit)
    assert "Ready" in text and "Post messages: yes" in text and "Not usable" not in text
    assert [label for label, _ in buttons(edit)] == [
        "Use as default chat", "Remember", "Ignore"]
    chat = known(db, CH)
    assert chat is not None and chat.usable and chat.check.linked_id == GR


def test_edit_and_delete_rights_are_shown_and_recommended_but_not_required(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        tg.my_chat_member(CH, "administrator", can_post_messages=True)
        wait_until(lambda: bool(texts(tg)))
    [report] = by_method(tg, "sendMessage")
    assert "Edit messages: no" in report.text and "Also allow Edit messages" in report.text
    assert "Use as default chat" in [label for label, _ in buttons(report)]  # the checks pass


def test_a_linked_group_without_the_bot_is_listed_then_fixed_in_the_same_report(
    tg: FakeTelegram, db: Path
):
    tg.members[GR] = {"status": "left"}
    with Running([], tg, db):
        tg.my_chat_member(CH, "administrator", **FULL)
        wait_until(lambda: bool(texts(tg)))
        [report] = by_method(tg, "sendMessage")
        assert "Bot there: left" in report.text
        assert f"discussion group {GR} of channel {CH}" in report.text and "Not usable" in report.text
        assert [label for label, _ in buttons(report)] == ["Ignore"]
        tg.my_chat_member(GR, "administrator")  # the bot is added to the discussion group
        wait_until(lambda: bool(edits(tg)))
    [edit] = edits(tg)
    assert edit.json is not None and edit.json["message_id"] == 501  # the channel's report
    assert "Ready" in edit_text(edit) and "Bot there: administrator" in edit_text(edit)
    assert "Use as default chat" in [label for label, _ in buttons(edit)]
    group_report = [t for t in texts(tg) if t.startswith('Group "News chat"')]
    assert len(group_report) == 1  # the group has its own report


def test_a_group_with_privacy_mode_on_and_no_admin_rights_is_listed(tg: FakeTelegram, db: Path):
    tg.members[GR] = {"status": "member"}
    with Running([], tg, db):
        tg.my_chat_member(CH, "administrator", **FULL)
        wait_until(lambda: bool(texts(tg)))
    [report] = by_method(tg, "sendMessage")
    assert "privacy mode is on" in report.text and "Bot there: member" in report.text


def test_a_plain_group_is_reported_with_whether_the_bot_may_send(tg: FakeTelegram, db: Path):
    tg.chats[-555] = {"id": -555, "type": "group", "title": "Family",
                      "permissions": {"can_send_messages": False}}
    with Running([], tg, db):
        tg.my_chat_member(-555, "member")
        wait_until(lambda: bool(texts(tg)))
    [report] = by_method(tg, "sendMessage")
    assert report.text.startswith('Group "Family"') and "Send messages: no" in report.text
    assert "may not send messages" in report.text


def test_private_chats_are_not_reported(tg: FakeTelegram, db: Path):
    tg.chats[321] = {"id": 321, "type": "private", "first_name": "Ann"}
    with Running([], tg, db):
        tg.my_chat_member(321, "kicked", old_status="member")  # a user blocked the bot
        settle(tg)
    assert not [r for r in tg.tg if r.method != "setMyCommands"] and known(db, 321) is None


def test_a_chat_added_before_the_first_claim_is_stored_and_reported_after_it(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.WARNING)
    tg.chats[321] = {"id": 321, "type": "private", "first_name": "Ann"}
    with Running([], tg, db, admin=None):
        code = logged_code(caplog)
        tg.my_chat_member(CH, "administrator", **FULL)
        tg.my_chat_member(321, "member")
        settle(tg)
        assert not tg.tg  # no Admin chat yet: nothing is sent
        stored = known(db, CH)
        assert stored is not None and stored.report_message_id is None and known(db, 321) is None
        tg.message(NEW, f"/claim {code}")
        wait_until(lambda: len(texts(tg, NEW)) == 2)  # the welcome, then the report
        settle(tg)
    welcome, report = texts(tg, NEW)
    assert "Admin chat" in welcome
    assert report.startswith('Channel "News"') and "Ready" in report
    assert [m for m in by_method(tg, "sendMessage") if m.chat_id != NEW] == []
    stored = known(db, CH)
    assert stored is not None and stored.report_chat_id == NEW and stored.report_message_id


# ---- the buttons --------------------------------------------------------------------------------
def ready_report(tg: FakeTelegram) -> None:
    """CH becomes ready and its report is out. Settled, so the update is handled before the
    test changes the fake's rights: the first report may come from the start-up check of the
    chats in use, while the update itself is still queued and would be checked later."""
    tg.my_chat_member(CH, "administrator", **FULL)
    wait_until(lambda: bool(texts(tg)))
    settle(tg)


def test_use_as_default_chat_stores_the_default_and_watches_follow_it(tg: FakeTelegram, db: Path):
    with_watches(db, tech=None, tv=None, other=7)
    with Running([], tg, db):
        ready_report(tg)
        assert users_of_chat(db, CH).watches == ()
        tg.press(ADMIN, encode_callback("chatdef", str(CH)), message_id=501)
        wait_until(lambda: bool(edits(tg)))
    with WatchStore(db) as store:
        assert store.chat_settings()["default_chat_id"] == CH
        assert store.known_chat(CH).remembered  # type: ignore[union-attr]
    assert users_of_chat(db, CH).watches == ("tech", "tv")  # those without a chat_id follow it
    [edit] = edits(tg)
    assert edit.json is not None and edit.json["message_id"] == 501
    assert "default chat" in edit_text(edit)
    assert [label for label, _ in buttons(edit)] == ["Ignore"]
    assert any(q.method == "getChat" and q.json == {"chat_id": CH} for q in tg.queries)


def users_of_chat(db: Path, chat: int):  # type: ignore[no-untyped-def]
    with WatchStore(db) as store:
        return users_of(store, chat)


def test_an_unusable_chat_cannot_become_the_default(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.my_chat_member(CH, "administrator", can_post_messages=False)
        wait_until(lambda: bool(texts(tg)))
        tg.press(ADMIN, encode_callback("chatdef", str(CH)), message_id=501)  # an old button
        tg.press(ADMIN, encode_callback("chatmem", str(CH)), message_id=501)
        settle(tg)
    with WatchStore(db) as store:
        assert "default_chat_id" not in store.chat_settings()
        assert not store.known_chat(CH).remembered  # type: ignore[union-attr]


def test_remember_keeps_the_chat_and_changes_the_buttons(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        ready_report(tg)
        tg.press(ADMIN, encode_callback("chatmem", str(CH)), message_id=501)
        wait_until(lambda: bool(edits(tg)))
    [edit] = edits(tg)
    assert "Remembered" in edit_text(edit)
    assert [label for label, _ in buttons(edit)] == ["Use as default chat", "Ignore"]
    with WatchStore(db) as store:
        assert store.known_chat(CH).remembered  # type: ignore[union-attr]
        assert "default_chat_id" not in store.chat_settings()


def test_a_new_default_chat_takes_over_the_marker_from_the_old_one(tg: FakeTelegram, db: Path):
    tg.add_channel(CH2, GR, title="Deals")
    with Running([], tg, db):
        ready_report(tg)
        tg.my_chat_member(CH2, "administrator", **FULL)
        wait_until(lambda: len(texts(tg)) == 2)
        tg.press(ADMIN, encode_callback("chatdef", str(CH)), message_id=501)
        wait_until(lambda: len(edits(tg)) == 1)
        tg.press(ADMIN, encode_callback("chatdef", str(CH2)), message_id=501 + 1)
        wait_until(lambda: len(edits(tg)) == 3)
    [_, new, old] = edits(tg)  # CH2's report, then CH's: no longer the default
    assert "This is the default chat" in edit_text(new)
    assert "default chat" not in edit_text(old).replace("Use as default chat", "")
    assert "Use as default chat" in [label for label, _ in buttons(old)]


def test_ignore_asks_and_confirm_leaves_the_chat_and_forgets_it(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        ready_report(tg)
        tg.press(ADMIN, encode_callback("chatign", str(CH)), message_id=501)
        wait_until(lambda: bool(edits(tg)))
        [ask] = edits(tg)
        assert [label for label, _ in buttons(ask)] == ["Confirm", "Cancel"]
        assert "Leave" in edit_text(ask) and tg.left == []  # nothing happens before Confirm
        confirm = dict((label, data) for label, data in buttons(ask))["Confirm"]
        tg.press(ADMIN, confirm, message_id=501)
        wait_until(lambda: len(edits(tg)) == 2 and tg.left == [CH])
        settle(tg)  # the "left" update the bot gets afterwards does not bring the chat back
    assert by_method(tg, "leaveChat")[0].json == {"chat_id": CH}
    assert "Left" in edit_text(edits(tg)[1]) and edits(tg)[1].json["reply_markup"] == {  # type: ignore[index]
        "inline_keyboard": []}
    assert known(db, CH) is None
    assert len(texts(tg)) == 1  # no new report, no warning


def test_cancel_changes_nothing(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        ready_report(tg)
        tg.press(ADMIN, encode_callback("chatign", str(CH)), message_id=501)
        wait_until(lambda: bool(edits(tg)))
        tg.press(ADMIN, encode_callback("chatno", str(CH)), message_id=501)
        wait_until(lambda: len(edits(tg)) == 2)
        settle(tg)
    assert tg.left == [] and by_method(tg, "leaveChat") == []
    back = edits(tg)[1]
    assert [label for label, _ in buttons(back)] == ["Use as default chat", "Remember", "Ignore"]
    assert known(db, CH) is not None


def test_a_button_of_a_forgotten_chat_is_answered(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.press(ADMIN, encode_callback("chatdef", str(CH)), message_id=501)
        tg.press(ADMIN, "chatdef:junk")
        wait_until(lambda: len(texts(tg)) == 2)
    assert all("don't know that chat" in t for t in texts(tg))


# ---- chats in use -------------------------------------------------------------------------------
def test_removal_from_a_chat_a_watch_uses_warns_naming_the_watches(tg: FakeTelegram, db: Path):
    with_watches(db, tech=CH, tv=CH, other=7)
    with Running([], tg, db):
        ready_report(tg)
        tg.my_chat_member(CH, "kicked", old_status="administrator")
        wait_until(lambda: len(texts(tg)) == 2)  # the warning is a new message
        settle(tg)
    warning = texts(tg)[1]
    assert warning.startswith("Removed from News:") and "Watches tech, tv" in warning
    assert "other" not in warning and "To fix" in warning
    assert "no longer in this chat" in edit_text(edits(tg)[-1])  # the report says so too
    with WatchStore(db) as store:
        assert store.paused_names("mydealz") == set()  # nothing is paused


def test_losing_rights_in_a_chat_in_use_warns_once(tg: FakeTelegram, db: Path):
    with_watches(db, tech=CH)
    with Running([], tg, db):
        ready_report(tg)
        tg.my_chat_member(CH, "administrator", old_status="administrator",
                          can_post_messages=False)
        wait_until(lambda: len(texts(tg)) == 2)
        tg.my_chat_member(CH, "administrator", old_status="administrator",
                          can_post_messages=False, can_edit_messages=True)
        settle(tg)
    warning = texts(tg)[1]
    assert warning.startswith("Lost rights in News:") and "Watch tech" in warning
    assert "Post messages right" in warning
    assert len(texts(tg)) == 2  # still unusable: not warned again


def test_the_default_chat_losing_rights_warns_with_the_watches_that_follow_it(
    tg: FakeTelegram, db: Path
):
    with_watches(db, tech=None, other=7)
    with WatchStore(db) as store:
        store.set_chat_setting("default_chat_id", CH)
    with Running([], tg, db):
        ready_report(tg)
        tg.my_chat_member(CH, "kicked", old_status="administrator")
        wait_until(lambda: len(texts(tg)) == 2)
    warning = texts(tg)[1]
    assert "Watch tech" in warning and "the default chat" in warning and "other" not in warning


def test_a_discussion_group_that_loses_the_bot_warns_for_the_channels_watches(
    tg: FakeTelegram, db: Path
):
    with_watches(db, tech=CH)
    with Running([], tg, db):
        ready_report(tg)
        tg.my_chat_member(GR, "kicked", old_status="administrator")
        wait_until(lambda: len(texts(tg)) == 2)
    warning = texts(tg)[1]
    assert "Removed from News chat (the discussion group of News)" in warning
    assert "Watch tech" in warning


def test_removal_from_a_chat_nobody_uses_only_edits_the_report(tg: FakeTelegram, db: Path):
    with_watches(db, tech=7)
    with Running([], tg, db):
        ready_report(tg)
        tg.my_chat_member(CH, "kicked", old_status="administrator")
        wait_until(lambda: bool(edits(tg)))
        settle(tg)
    assert len(texts(tg)) == 1
    assert [label for label, _ in buttons(edits(tg)[0])] == []  # nothing to press


def test_removal_from_a_chat_never_reported_warns_only_if_it_is_in_use(
    tg: FakeTelegram, db: Path
):
    with_watches(db, tech=CH)
    with Running([], tg, db):
        wait_until(lambda: bool(texts(tg)))  # CH is in use: reported at start
        tg.my_chat_member(CH, "kicked", old_status="administrator")
        tg.my_chat_member(CH2, "kicked", old_status="administrator")  # not in use, not known
        wait_until(lambda: len(texts(tg)) == 2)
        settle(tg)
    [_, warning] = texts(tg)
    assert "Watch tech" in warning and known(db, CH2) is None


# ---- the listener and the store -------------------------------------------------------------
def test_every_getupdates_call_asks_for_my_chat_member_with_the_same_list(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        ready_report(tg)
        settle(tg)
    polls = [q for q in tg.queries if q.method == "getUpdates"]
    assert len(polls) > 2
    assert all(q.json is not None and q.json["allowed_updates"] == ALLOWED_UPDATES for q in polls)
    assert "my_chat_member" in ALLOWED_UPDATES


def test_known_chats_are_stored_with_kind_title_linked_group_and_last_check(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        tg.my_chat_member(CH, "administrator", can_post_messages=False)
        wait_until(lambda: bool(texts(tg)))
    con = sqlite3.connect(db)
    try:
        [row] = con.execute(
            "SELECT chat_id, kind, title, linked_chat_id, usable FROM known_chats").fetchall()
    finally:
        con.close()
    assert row == (CH, "channel", "News", GR, 0)
    chat = known(db, CH)
    assert chat is not None
    assert chat.check.problems and chat.check.status == "administrator"
    assert dict(chat.check.rights)["Post messages"] is False


def test_the_known_chats_table_is_added_to_an_older_state_file(tmp_path: Path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE chat_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    con.commit()
    con.close()
    with WatchStore(path) as store:
        assert store.known_chats() == []


# ---- /addchat: the guide and the @username / forwarded post fallback ---------------------------
def test_addchat_explains_the_steps_with_deep_links_to_the_bot(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.message(ADMIN, "/addchat")
        wait_until(lambda: bool(texts(tg)))
    [text] = texts(tg)
    assert "https://t.me/ka_test_bot?startchannel&admin=post_messages+edit_messages+delete_messages" \
        in text
    assert "https://t.me/ka_test_bot?startgroup" in text
    assert "discussion group" in text and "report" in text.lower()
    assert "@username" in text and "forward" in text.lower()  # the fallback is explained


def test_help_lists_addchat(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.message(ADMIN, "/help")
        wait_until(lambda: bool(texts(tg)))
    assert "/addchat" in texts(tg)[0]


def test_a_username_in_the_admin_chat_produces_the_same_report(tg: FakeTelegram, db: Path):
    tg.chats[CH]["username"] = "newsflash"
    with Running([], tg, db):
        tg.message(ADMIN, "@NewsFlash")
        wait_until(lambda: bool(texts(tg)))
    [report] = by_method(tg, "sendMessage")
    assert report.chat_id == ADMIN
    assert 'Channel "News"' in report.text and f"(id {CH})" in report.text
    assert "Bot: administrator" in report.text and "Ready" in report.text
    assert [label for label, _ in buttons(report)] == ["Use as default chat", "Remember", "Ignore"]
    chat = known(db, CH)
    assert chat is not None and chat.usable and chat.report_message_id == 501
    assert any(q.method == "getChat" and q.json == {"chat_id": "@NewsFlash"} for q in tg.queries)


def test_a_forwarded_channel_post_produces_the_report_with_what_to_fix(
    tg: FakeTelegram, db: Path
):
    tg.members[CH] = {"status": "left"}  # the bot was never added: the report says so
    with Running([], tg, db):
        tg.message(ADMIN, "A post text", forward_channel=CH)
        wait_until(lambda: bool(texts(tg)))
    [report] = by_method(tg, "sendMessage")
    assert 'Channel "News"' in report.text and "Not usable yet" in report.text
    assert "Bot: left" in report.text and "Post messages right" in report.text
    assert [label for label, _ in buttons(report)] == ["Ignore"]
    assert known(db, CH) is not None


def test_a_forwarded_post_of_a_known_chat_edits_its_report_and_buttons_work(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        ready_report(tg)
        tg.message(ADMIN, "", forward_channel=CH)
        wait_until(lambda: bool(edits(tg)))
        tg.press(ADMIN, encode_callback("chatdef", str(CH)), message_id=501)
        wait_until(lambda: len(edits(tg)) >= 2)
    assert len(texts(tg)) == 1
    with WatchStore(db) as store:
        assert store.chat_settings()["default_chat_id"] == CH


def test_an_unknown_username_gets_a_clear_error(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.message(ADMIN, "@nosuchchannel")
        wait_until(lambda: bool(texts(tg)))
    [text] = texts(tg)
    assert "@nosuchchannel" in text and "chat not found" in text
    assert "forward" in text.lower()  # private channels have no @username
    assert not by_method(tg, "getChatMember")


def test_a_username_of_a_person_or_the_admin_chat_is_refused(tg: FakeTelegram, db: Path):
    tg.chats[321] = {"id": 321, "type": "private", "first_name": "Ann", "username": "ann_x"}
    tg.chats[ADMIN] = {"id": ADMIN, "type": "supergroup", "username": "adminplace"}
    with Running([], tg, db):
        tg.message(ADMIN, "@ann_x")
        wait_until(lambda: len(texts(tg)) == 1)
        tg.message(ADMIN, "@adminplace")
        wait_until(lambda: len(texts(tg)) == 2)
    assert "only channels and groups" in texts(tg)[0]
    assert "this chat" in texts(tg)[1]
    assert known(db, 321) is None and known(db, ADMIN) is None


def test_ordinary_talk_and_other_chats_do_not_trigger_the_fallback(tg: FakeTelegram, db: Path):
    tg.chats[CH]["username"] = "newsflash"
    with Running([], tg, db):
        tg.message(ADMIN, "see @newsflash for news")
        tg.message(555, "@newsflash")
        settle(tg)
    assert not by_method(tg, "sendMessage") or all(
        "ka_test_bot" not in t and "News" not in t for t in texts(tg))
    assert known(db, CH) is None


# ---- /chats: the list, [Set default], [Forget] -------------------------------------------------
def chats_messages(tg: FakeTelegram) -> list[TgRequest]:
    return [r for r in by_method(tg, "sendMessage") if r.chat_id == ADMIN]


def test_chats_lists_known_chats_with_rights_group_users_and_default(tg: FakeTelegram, db: Path):
    tg.add_channel(CH2, None, title="Deals")
    with_watches(db, tech=CH, tv=None, other=CH2)
    with Running([], tg, db):
        ready_report(tg)
        tg.my_chat_member(CH2, "administrator", can_post_messages=False)
        wait_until(lambda: len(texts(tg)) == 3)  # the second report and a warning (CH2 is in use)
        tg.press(ADMIN, encode_callback("chatdef", str(CH)), message_id=501)
        wait_until(lambda: bool(edits(tg)))
        tg.message(ADMIN, "/chats")
        wait_until(lambda: len(texts(tg)) == 5)  # two reports, the warning, two entries
    entries = {m.text.split('"')[1]: m for m in chats_messages(tg)[-2:]}
    first, second = entries["News"], entries["Deals"]
    assert 'Channel "News"' in first.text and "ready" in first.text
    assert 'Discussion group: "News chat"' in first.text
    assert "Used by: tech, tv" in first.text and "default chat" in first.text.lower()
    assert [label for label, _ in buttons(first)] == ["Forget"]  # already the default
    assert 'Channel "Deals"' in second.text and "Not usable" in second.text
    assert "Used by: other" in second.text and "Discussion group: none" in second.text
    assert [label for label, _ in buttons(second)] == ["Forget"]  # unusable: cannot be default


def test_chats_without_known_chats_points_to_addchat(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.message(ADMIN, "/chats")
        wait_until(lambda: bool(texts(tg)))
    assert "/addchat" in texts(tg)[0]


def test_help_lists_chats(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.message(ADMIN, "/help")
        wait_until(lambda: bool(texts(tg)))
    assert "/chats" in texts(tg)[0]


def test_set_default_takes_effect_for_watches_without_chat_id(tg: FakeTelegram, db: Path):
    with_watches(db, tech=None, other=7)
    with Running([], tg, db):
        ready_report(tg)
        tg.message(ADMIN, "/chats")
        wait_until(lambda: len(texts(tg)) == 2)
        [_, listing] = chats_messages(tg)
        data = dict(buttons(listing))["Set default"]
        assert users_of_chat(db, CH).watches == ()
        tg.press(ADMIN, data, message_id=listing_id(tg))
        wait_until(lambda: len(edits(tg)) == 1)
    with WatchStore(db) as store:
        assert store.chat_settings()["default_chat_id"] == CH
    assert users_of_chat(db, CH).watches == ("tech",)
    assert "default chat" in edit_text(edits(tg)[-1]).lower()
    assert [label for label, _ in buttons(edits(tg)[-1])] == ["Forget"]


def listing_id(tg: FakeTelegram) -> int:
    return 502  # the second message of the Admin chat


def test_set_default_of_an_unusable_chat_is_refused(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.my_chat_member(CH, "administrator", can_post_messages=False)
        wait_until(lambda: bool(texts(tg)))
        tg.press(ADMIN, encode_callback("chatset", str(CH)), message_id=502)  # a stale button
        settle(tg)
    with WatchStore(db) as store:
        assert "default_chat_id" not in store.chat_settings()


def test_forget_is_refused_while_a_watch_uses_the_chat(tg: FakeTelegram, db: Path):
    with_watches(db, tech=CH, tv=CH)
    with Running([], tg, db):
        ready_report(tg)
        tg.press(ADMIN, encode_callback("chatforget", str(CH)), message_id=501)
        wait_until(lambda: len(texts(tg)) == 2)
    assert "tech" in texts(tg)[1] and "tv" in texts(tg)[1]
    assert known(db, CH) is not None


def test_forget_is_refused_for_the_default_chat(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        ready_report(tg)
        tg.press(ADMIN, encode_callback("chatdef", str(CH)), message_id=501)
        wait_until(lambda: bool(edits(tg)))
        tg.press(ADMIN, encode_callback("chatforget", str(CH)), message_id=501)
        wait_until(lambda: len(texts(tg)) == 2)
    assert "default chat" in texts(tg)[1]
    assert known(db, CH) is not None


def test_forget_of_an_unused_chat_forgets_it_and_the_bot_stays(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        ready_report(tg)
        tg.message(ADMIN, "/chats")
        wait_until(lambda: len(texts(tg)) == 2)
        [_, listing] = chats_messages(tg)
        tg.press(ADMIN, dict(buttons(listing))["Forget"], message_id=502)
        wait_until(lambda: bool(edits(tg)))
        settle(tg)
    assert known(db, CH) is None
    assert tg.left == [] and by_method(tg, "leaveChat") == []
    assert "Forgot" in edit_text(edits(tg)[-1])


def test_export_does_not_contain_the_default_chat(tg: FakeTelegram, db: Path):
    with_watches(db, tech=None)
    with Running([], tg, db):
        ready_report(tg)
        tg.press(ADMIN, encode_callback("chatdef", str(CH)), message_id=501)
        wait_until(lambda: bool(edits(tg)))
        tg.message(ADMIN, "/export")
        wait_until(lambda: bool(by_method(tg, "sendDocument")))
    [doc] = by_method(tg, "sendDocument")
    body = doc.files["document"].decode()
    assert "default_chat_id" not in body and str(CH) not in body


# ---- review fixes: Ignore while in use, Watches of a disabled Source ----------------------------
def test_ignore_is_refused_while_a_watch_uses_the_chat(tg: FakeTelegram, db: Path):
    with_watches(db, tech=CH, tv=CH)
    with Running([], tg, db):
        ready_report(tg)
        settle(tg)
        before = len(edits(tg))  # CH, in use, was reported at start: the my_chat_member edits it
        tg.press(ADMIN, encode_callback("chatign", str(CH)), message_id=501)
        wait_until(lambda: len(texts(tg)) == 2)
        # a stale Confirm (the Watch was added after the question) is refused as well
        tg.press(ADMIN, encode_callback("chatleave", str(CH)), message_id=501)
        wait_until(lambda: len(texts(tg)) == 3)
        settle(tg)
    for refusal in texts(tg)[1:]:
        assert "Watches tech, tv" in refusal and "ignore" in refusal
    assert len(edits(tg)) == before and tg.left == [] and by_method(tg, "leaveChat") == []
    assert known(db, CH) is not None


def test_ignore_is_refused_for_the_default_chat(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        ready_report(tg)
        tg.press(ADMIN, encode_callback("chatdef", str(CH)), message_id=501)
        wait_until(lambda: bool(edits(tg)))
        tg.press(ADMIN, encode_callback("chatign", str(CH)), message_id=501)
        tg.press(ADMIN, encode_callback("chatleave", str(CH)), message_id=501)
        wait_until(lambda: len(texts(tg)) == 3)
        settle(tg)
    assert all("the default chat" in t for t in texts(tg)[1:])
    assert tg.left == [] and len(edits(tg)) == 1
    with WatchStore(db) as store:
        assert store.chat_settings().get("default_chat_id") == CH
    assert known(db, CH) is not None


def test_watches_of_a_disabled_source_count_as_users(tg: FakeTelegram, db: Path):
    with_watches(db, tech=CH)
    with WatchStore(db) as store:
        store.set_enabled("mydealz", False)
        assert users_of(store, CH).watches == ("tech",)
    with Running([], tg, db):
        ready_report(tg)
        tg.press(ADMIN, encode_callback("chatforget", str(CH)), message_id=501)
        tg.message(ADMIN, "/chats")
        wait_until(lambda: len(texts(tg)) == 3)
        tg.my_chat_member(CH, "kicked", old_status="administrator")
        wait_until(lambda: len(texts(tg)) == 4)
        settle(tg)
    assert "tech" in texts(tg)[1] and known(db, CH) is not None
    assert "Used by: tech" in texts(tg)[2]
    assert texts(tg)[3].startswith("Removed from News:") and "Watch tech" in texts(tg)[3]


# ---- chats in use that the bot never heard of from Telegram -----------------------------------
def test_a_chat_in_use_that_is_not_a_known_chat_is_reported_at_start_and_listed_in_the_menu(
    tg: FakeTelegram, db: Path
):
    """The default chat and a Watch's chat were set by id, before Known chats existed:
    no `my_chat_member` ever told the bot of them. The Menu's Chats lists them all the same."""
    tg.add_channel(CH2, None, title="Deals")
    with_watches(db, tech=CH, other=7)  # 7: a person, not a channel or group
    with WatchStore(db) as store:
        store.set_chat_setting("default_chat_id", CH)
    with Running([], tg, db):
        wait_until(lambda: bool(texts(tg)))  # News is reported at start
        tg.my_chat_member(CH2, "administrator", **FULL)  # the Hearted chat, added later
        wait_until(lambda: len(texts(tg)) == 2)
        tg.press(ADMIN, menu_button("chats"), message_id=8000)
        wait_until(lambda: len(texts(tg)) == 4)
    assert 'Channel "News"' in texts(tg)[0] and "Ready" in texts(tg)[0]
    listed = {m.split('"')[1] for m in texts(tg)[2:]}
    assert listed == {"News", "Deals"}
    news = known(db, CH)
    assert news is not None and news.usable and news.report_message_id == 501
    assert known(db, 7) is None


def test_a_chat_in_use_is_reported_once_not_at_every_start(tg: FakeTelegram, db: Path):
    with_watches(db, tech=CH)
    with Running([], tg, db):
        wait_until(lambda: bool(texts(tg)))
        settle(tg)
    with Running([], tg, db):
        settle(tg)
    assert len(texts(tg)) == 1
