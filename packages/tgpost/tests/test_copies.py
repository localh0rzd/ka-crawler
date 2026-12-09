"""The Hearted copy: crash-safe send, the marker on the original, Watches that only grow."""

from __future__ import annotations

import sqlite3
from dataclasses import replace

import httpx
import pytest

from tgpost import (
    COPY_MARKER, STOPPED_TEXT, HeartedCopies, Post, PostKey, Poster, PostStore, TelegramError, copy_key,
    copy_post, is_copy_watch, message_link,
)
from tgpost.store import rename_watch
from tgpost.testing import FakeTelegram

from .conftest import SOURCE

CHAT = -1001000000001
HEARTED = -1003333333333
ITEM = "1"
A = PostKey(SOURCE, "a", ITEM)
B = PostKey(SOURCE, "b", ITEM)


def post(n: int = 2, text: str = "body") -> Post:
    return Post(tuple(f"https://img.example/p{i}" for i in range(n)), "Title", text, "https://x/1")


@pytest.fixture
def copies(poster: Poster, store: PostStore) -> HeartedCopies:
    return HeartedCopies(store, poster, SOURCE)


def original(poster: Poster, store: PostStore, key: PostKey, chat: int = CHAT) -> None:
    poster.send_post(chat, key, post())
    first = store.messages(key)[0]
    store.set_hearted(first.chat_id, first.message_id, True)


def test_the_copy_key_is_not_a_watch_and_is_left_out_of_the_items_posts(
    poster: Poster, store: PostStore
):
    original(poster, store, A)
    assert is_copy_watch(copy_key(SOURCE, ITEM, HEARTED).watch)
    assert not is_copy_watch("a")
    poster.send_post(HEARTED, copy_key(SOURCE, ITEM, HEARTED), post())
    assert store.posts_of_item(SOURCE, ITEM) == [A]


def test_message_link_is_a_t_me_link_for_channels_only():
    assert message_link(-1003333333333, 7) == "https://t.me/c/3333333333/7"
    assert message_link(-5, 7) is None and message_link(111, 7) is None


def test_nothing_is_copied_without_a_hearted_original(copies: HeartedCopies, poster: Poster,
                                                     store: PostStore, tg: FakeTelegram):
    poster.send_post(CHAT, A, post())
    n = len(tg.sent)
    assert copies.sync(ITEM, HEARTED, post(), "") is None
    assert len(tg.sent) == n and not copies.pending(ITEM, HEARTED)


def test_sync_sends_the_copy_with_the_watches_line_and_marks_the_original_once(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram
):
    original(poster, store, A)
    assert copies.pending(ITEM, HEARTED)
    key = copies.sync(ITEM, HEARTED, post(), "")
    assert key == copy_key(SOURCE, ITEM, HEARTED)
    rows = store.messages(key)
    assert rows and all(r.chat_id == HEARTED for r in rows)
    sent = [r for r in tg.sent if str(r.chat_id) == str(HEARTED)]
    assert sent[0].media[0]["caption"].startswith(f"Title\n🔎 {SOURCE}: a\n")
    head = store.messages(A)[0]
    assert (head.text or "").startswith(
        f"{COPY_MARKER} https://t.me/c/3333333333/{rows[0].message_id}")
    assert copies.target(ITEM, HEARTED) == key and not copies.pending(ITEM, HEARTED)
    n = len(tg.sent)
    copies.sync(ITEM, HEARTED, post(), "")  # unchanged: no Telegram call, no second marker
    assert len(tg.sent) == n


def test_a_second_original_adds_its_watch_and_gets_its_own_marker(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram
):
    original(poster, store, A)
    copies.sync(ITEM, HEARTED, post(), "")
    original(poster, store, B, CHAT - 1)
    assert copies.pending(ITEM, HEARTED)
    copies.sync(ITEM, HEARTED, post(), "")
    rec = store.copy(SOURCE, ITEM, HEARTED)
    assert rec is not None and rec.watches == ("a", "b") and rec.marked == ("a", "b")
    assert len([r for r in tg.sent if r.method == "sendMediaGroup"
                and str(r.chat_id) == str(HEARTED)]) == 1
    assert (store.messages(B)[0].text or "").startswith(COPY_MARKER)
    shown = [r for r in tg.sent if r.method == "editMessageCaption"
             and str(r.chat_id) == str(HEARTED)]
    assert shown and shown[-1].json["caption"].startswith(f"Title\n🔎 {SOURCE}: a, b\n")  # type: ignore[index]


def test_the_watches_never_shrink_when_a_heart_goes_away(
    copies: HeartedCopies, poster: Poster, store: PostStore
):
    original(poster, store, A)
    original(poster, store, B, CHAT - 1)
    copies.sync(ITEM, HEARTED, post(), "")
    first = store.messages(B)[0]
    store.set_hearted(first.chat_id, first.message_id, False)  # the item is still Hearted via A
    copies.sync(ITEM, HEARTED, post(), "")
    rec = store.copy(SOURCE, ITEM, HEARTED)
    assert rec is not None and rec.watches == ("a", "b") and not rec.stopped


def test_a_crash_after_the_album_resumes_without_a_second_copy_or_a_gap(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram
):
    original(poster, store, A)
    tg.tg_script = lambda r, n: (
        httpx.Response(400, json={"ok": False, "description": "boom"})
        if r.method == "sendMessage" and str(r.chat_id) == str(HEARTED) else None)
    with pytest.raises(TelegramError):
        copies.sync(ITEM, HEARTED, post(), "")
    rec = store.copy(SOURCE, ITEM, HEARTED)
    assert rec is not None and not rec.done
    assert copies.target(ITEM, HEARTED) is None  # not yet a place for notices
    assert copies.exists(ITEM, HEARTED) and copies.pending(ITEM, HEARTED)
    tg.tg_script = lambda r, n: None
    copies.sync(ITEM, HEARTED, post(), "")  # the restart
    rec = store.copy(SOURCE, ITEM, HEARTED)
    assert rec is not None and rec.done
    sends = [r.method for r in tg.sent if str(r.chat_id) == str(HEARTED)]
    assert sends == ["sendMediaGroup", "sendMessage"]  # one album, one body
    roles = [m.role for m in store.messages(copy_key(SOURCE, ITEM, HEARTED))]
    assert roles.count("album") == 2 and roles.count("desc") == 1


def test_a_failing_marker_is_logged_and_not_retried(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram
):
    original(poster, store, A)
    tg.tg_script = lambda r, n: (
        httpx.Response(400, json={"ok": False, "description": "boom"})
        if r.method == "editMessageCaption" else None)
    copies.sync(ITEM, HEARTED, post(), "")  # no exception
    rec = store.copy(SOURCE, ITEM, HEARTED)
    assert rec is not None and rec.done and rec.marked == ("a",)
    assert not copies.pending(ITEM, HEARTED)


def test_the_copy_is_edited_in_place_when_the_item_changes(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram
):
    original(poster, store, A)
    copies.sync(ITEM, HEARTED, post(), "")
    n = len(tg.sent)
    copies.sync(ITEM, HEARTED, Post(post().photos, "New title", "body", "https://x/1"), "")
    edits = tg.sent[n:]
    assert [r.method for r in edits] == ["editMessageCaption"]
    assert str(edits[0].chat_id) == str(HEARTED)
    assert "New title" in edits[0].json["caption"]  # type: ignore[index]


def test_renaming_a_watch_renames_it_in_the_copies(
    copies: HeartedCopies, poster: Poster, store: PostStore, db
):
    original(poster, store, A)
    copies.sync(ITEM, HEARTED, post(), "")
    rename_watch(db, SOURCE, "a", "z")
    db.commit()
    rec = store.copy(SOURCE, ITEM, HEARTED)
    assert rec is not None and rec.watches == ("z",) and rec.marked == ("z",)


def test_copy_post_names_the_watches():
    assert copy_post(post(), "mydealz", ("x", "y")).caption == "Title\n🔎 mydealz: x, y"


def test_mark_post_is_idempotent_and_keeps_the_post_tracked(
    poster: Poster, store: PostStore, tg: FakeTelegram
):
    poster.send_post(CHAT, A, post(0))  # a text header
    poster.mark_post(A, "MARK")
    poster.mark_post(A, "MARK")
    edits = [r for r in tg.sent if r.method == "editMessageText"]
    assert len(edits) == 1 and edits[0].json["text"].startswith("MARK\nTitle")  # type: ignore[index]
    assert (store.messages(A)[0].text or "").startswith("MARK\n")


# ---- stopping and the end of a copy ---------------------------------------------------------
def copied(copies: HeartedCopies, poster: Poster, store: PostStore, key: PostKey = A) -> PostKey:
    original(poster, store, key)
    made = copies.sync(ITEM, HEARTED, post(), "")
    assert made is not None
    return made


def deletes(tg: FakeTelegram, chat: int) -> list[int]:
    return [r.json["message_id"] for r in tg.sent  # type: ignore[index]
            if r.method == "deleteMessage" and str(r.chat_id) == str(chat)]


@pytest.mark.parametrize("which", ["first", "last"])
def test_a_poo_count_on_any_message_of_the_copy_stops_and_deletes_it(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram,
    hearted_log: list[tuple[object, bool]], which: str,
):
    key = copied(copies, poster, store)
    rows = store.messages(key)
    row = rows[0] if which == "first" else rows[-1]
    tg.heart_count(row.chat_id, row.message_id, 1, emoji="💩")
    poster.poll_reactions()
    assert hearted_log == [(key, False)]
    assert not store.is_item_hearted(SOURCE, ITEM)
    assert copies.has_stopped(HEARTED) and not copies.exists(ITEM, HEARTED)
    assert copies.end_stopped(HEARTED) == []
    assert sorted(deletes(tg, HEARTED)) == sorted(r.message_id for r in rows)
    assert store.messages(key) == [] and store.copy(SOURCE, ITEM, HEARTED) is None
    assert not copies.has_stopped(HEARTED)


def test_a_poo_from_a_user_in_a_group_stops_the_copy(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram,
    hearted_log: list[tuple[object, bool]],
):
    key = copied(copies, poster, store)
    row = store.messages(key)[1]
    tg.heart(row.chat_id, row.message_id, emoji="💩", user=5)
    poster.poll_reactions()
    assert hearted_log == [(key, False)] and copies.has_stopped(HEARTED)


def test_a_poo_on_an_original_dismisses_it_and_stops_the_copy(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram,
    hearted_log: list[tuple[object, bool]],
):
    copied(copies, poster, store)
    row = store.messages(A)[0]
    tg.queue_update({"message_reaction_count": {
        "chat": {"id": row.chat_id}, "message_id": row.message_id, "reactions": [
            {"type": {"type": "emoji", "emoji": "❤"}, "total_count": 1},
            {"type": {"type": "emoji", "emoji": "💩"}, "total_count": 1}]}})
    poster.poll_reactions()
    assert store.is_dismissed(A) and not store.is_item_hearted(SOURCE, ITEM)
    assert copies.has_stopped(HEARTED)  # the copy is stopped with the last heart (see test_dismiss)


def test_a_heart_on_the_copy_is_not_a_heart_on_any_post(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram,
    hearted_log: list[tuple[object, bool]],
):
    key = copied(copies, poster, store)
    row = store.messages(key)[0]
    tg.heart_count(row.chat_id, row.message_id, 2)
    tg.heart(store.messages(key)[1].chat_id, store.messages(key)[1].message_id, user=3)
    poster.poll_reactions()
    assert hearted_log == []
    assert store.is_hearted(A) and not store.is_hearted(key)
    assert not copies.has_stopped(HEARTED)


def test_taking_the_heart_off_the_original_stops_the_copy_but_not_while_another_post_keeps_it(
    copies: HeartedCopies, poster: Poster, store: PostStore
):
    copied(copies, poster, store)
    original(poster, store, B, CHAT - 1)
    a, b = store.messages(A)[0], store.messages(B)[0]
    store.set_hearted(b.chat_id, b.message_id, False)
    assert not copies.has_stopped(HEARTED)
    store.set_hearted(a.chat_id, a.message_id, False)
    assert copies.has_stopped(HEARTED)


def test_a_reaction_that_changes_nothing_does_not_stop_a_copy_whose_original_is_gone(
    copies: HeartedCopies, poster: Poster, store: PostStore
):
    copied(copies, poster, store)
    store.delete_messages(A)  # the original was deleted for no longer matching
    poster.send_post(CHAT - 1, B, post())
    b = store.messages(B)[0]
    store.set_hearted(b.chat_id, b.message_id, False)  # e.g. a 👍 on it: no heart event
    assert not copies.has_stopped(HEARTED)


def test_an_undeletable_copy_is_marked_and_dropped_from_the_map(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram
):
    key = copied(copies, poster, store)
    tg.tg_script = lambda r, n: (
        httpx.Response(400, json={"ok": False, "description": "Bad Request: message can't be deleted"})
        if r.method == "deleteMessage" else None)
    store.stop_copy(store.messages(key)[0].chat_id, store.messages(key)[0].message_id)
    copies.end(ITEM, HEARTED)
    edits = [r for r in tg.sent if r.method in ("editMessageCaption", "editMessageText")
             and str(r.chat_id) == str(HEARTED)]
    assert edits and all(STOPPED_TEXT in str(r.json) for r in edits[-2:])
    assert store.messages(key) == [] and store.copy(SOURCE, ITEM, HEARTED) is None


def test_a_failure_that_may_pass_keeps_the_copy_stopped_for_the_next_try(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram
):
    key = copied(copies, poster, store)
    row = store.messages(key)[0]
    store.stop_copy(row.chat_id, row.message_id)
    tg.tg_script = lambda r, n: (
        httpx.Response(502, json={"ok": False}) if r.method == "deleteMessage" else None)
    assert copies.end_stopped(HEARTED) == [ITEM]
    assert copies.has_stopped(HEARTED) and store.messages(key)
    tg.tg_script = lambda r, n: None
    assert copies.end_stopped(HEARTED) == [] and store.messages(key) == []


def test_a_stopped_copy_is_never_resumed_a_new_heart_makes_a_new_copy(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram
):
    key = copied(copies, poster, store)
    old_ids = {r.message_id for r in store.messages(key)}
    a = store.messages(A)[0]
    store.set_hearted(a.chat_id, a.message_id, False)
    store.set_hearted(a.chat_id, a.message_id, True)  # hearted again before the stop was carried out
    assert copies.pending(ITEM, HEARTED)
    new = copies.sync(ITEM, HEARTED, post(), "")
    assert new == key
    ids = {r.message_id for r in store.messages(key)}
    assert ids and not ids & old_ids
    assert set(deletes(tg, HEARTED)) == old_ids
    rec = store.copy(SOURCE, ITEM, HEARTED)
    assert rec is not None and rec.done and not rec.stopped
    # the original's marker names the new copy, not twice
    head = store.messages(A)[0].text or ""
    assert head.count(COPY_MARKER) == 1 and str(min(ids)) in head


def test_a_copy_deleted_by_hand_is_forgotten_when_an_edit_finds_it_gone(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram
):
    key = copied(copies, poster, store)
    tg.tg_script = lambda r, n: (
        httpx.Response(400, json={"ok": False, "description": "Bad Request: message to edit not found"})
        if r.method.startswith("edit") and str(r.chat_id) == str(HEARTED) else None)
    assert copies.sync(ITEM, HEARTED, replace(post(), caption="New title"), "") is None
    assert store.messages(key) == [] and store.copy(SOURCE, ITEM, HEARTED) is None
    tg.tg_script = lambda r, n: None
    assert copies.pending(ITEM, HEARTED)
    assert copies.sync(ITEM, HEARTED, post(), "") == key and store.messages(key)


def test_a_copy_whose_messages_are_gone_from_the_map_is_replaced_on_the_next_heart(
    copies: HeartedCopies, poster: Poster, store: PostStore
):
    key = copied(copies, poster, store)
    store.delete_messages(key)
    assert not copies.exists(ITEM, HEARTED) and copies.target(ITEM, HEARTED) is None
    assert copies.sync(ITEM, HEARTED, post(), "") == key
    assert store.messages(key)


def test_lost_forgets_a_copy_only_for_a_missing_message_error(
    copies: HeartedCopies, poster: Poster, store: PostStore
):
    copied(copies, poster, store)
    assert not copies.lost(ITEM, HEARTED, TelegramError("x", 400, "Bad Request: chat not found"))
    assert not copies.lost(ITEM, HEARTED, TelegramError("x", 429, "message not found"))
    assert store.copy(SOURCE, ITEM, HEARTED) is not None
    assert copies.lost(ITEM, HEARTED, TelegramError("x", 400, "Bad Request: message to be replied not found"))
    assert store.copy(SOURCE, ITEM, HEARTED) is None


def test_finish_forgets_the_record_of_a_gone_items_copy(
    copies: HeartedCopies, poster: Poster, store: PostStore
):
    key = copied(copies, poster, store)
    poster.mark_gone(key, "❌ ")
    copies.finish(ITEM, HEARTED)
    assert store.copy(SOURCE, ITEM, HEARTED) is None


def test_the_stopped_column_is_added_to_an_older_state_file(db: sqlite3.Connection):
    db.executescript(
        "CREATE TABLE hearted_copies (source TEXT NOT NULL, item_id TEXT NOT NULL, "
        "chat_id INTEGER NOT NULL, watches TEXT NOT NULL, marked TEXT NOT NULL DEFAULT '[]', "
        "done INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (source, item_id, chat_id));"
        "INSERT INTO hearted_copies VALUES ('s', '1', 5, '[\"a\"]', '[]', 1);")
    old = PostStore(db)
    rec = old.copy("s", "1", 5)
    assert rec is not None and rec.done and not rec.stopped


def test_a_new_marker_replaces_the_one_of_an_earlier_copy(poster: Poster, store: PostStore):
    poster.send_post(CHAT, A, post())
    poster.mark_post(A, f"{COPY_MARKER} https://t.me/c/3333333333/5")
    poster.mark_post(A, f"{COPY_MARKER} https://t.me/c/3333333333/9")
    head = store.messages(A)[0].text or ""
    assert head.count(COPY_MARKER) == 1 and "/9" in head


FORMER = -1004444444444


def test_a_poo_in_a_former_hearted_chat_changes_nothing(
    tg: FakeTelegram, clock, store: PostStore, hearted_log: list[tuple[object, bool]],
):
    """Review round 1, finding 3: the copies in a former chat are left alone, and a 💩 on one of
    them neither takes the hearts off the item nor stops the copy in the current chat."""
    from tgpost.testing import FakeClock  # noqa: F401  (clock fixture comes from conftest)

    from .conftest import TOKEN
    poster = Poster(tg.client, TOKEN, clock.sleep, clock, store, download=tg.download,
                    on_hearted=lambda key, on: hearted_log.append((key, on)),
                    hearted_chat=lambda: HEARTED)
    copies = HeartedCopies(store, poster, SOURCE)
    original(poster, store, A)
    old = copies.sync(ITEM, FORMER, post(), "")  # made while FORMER was the Hearted chat
    assert old is not None
    assert copies.sync(ITEM, HEARTED, post(), "") is not None
    row = store.messages(old)[0]
    tg.heart_count(row.chat_id, row.message_id, 1, emoji="💩")
    poster.poll_reactions()
    assert hearted_log == [] and store.is_item_hearted(SOURCE, ITEM)
    assert not copies.has_stopped(HEARTED) and not copies.has_stopped(FORMER)


def test_a_heart_count_after_a_stop_does_not_restart_following_until_it_was_zero(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram,
    hearted_log: list[tuple[object, bool]],
):
    """Review round 1, finding 7: in a channel, any later reaction count of the original (the
    heart count still above 0) is not a new heart after a 💩 stop."""
    key = copied(copies, poster, store)
    tg.heart_count(*(lambda m: (m.chat_id, m.message_id))(store.messages(key)[0]), 1, emoji="💩")
    poster.poll_reactions()
    assert hearted_log == [(key, False)] and not store.is_item_hearted(SOURCE, ITEM)
    row = store.messages(A)[0]
    tg.heart_count(row.chat_id, row.message_id, 2)  # another reaction came; ❤ count is still > 0
    poster.poll_reactions()
    assert hearted_log == [(key, False)] and not store.is_item_hearted(SOURCE, ITEM)
    tg.heart_count(row.chat_id, row.message_id, 0)  # the hearts are really gone ...
    poster.poll_reactions()
    tg.heart_count(row.chat_id, row.message_id, 1)  # ... and a new one is a new heart
    poster.poll_reactions()
    assert hearted_log[-1] == (A, True) and store.is_item_hearted(SOURCE, ITEM)


def test_a_user_heart_after_a_stop_in_a_group_is_a_new_heart(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram,
    hearted_log: list[tuple[object, bool]],
):
    key = copied(copies, poster, store)
    tg.heart(*(lambda m: (m.chat_id, m.message_id))(store.messages(key)[0]), emoji="💩", user=5)
    poster.poll_reactions()
    row = store.messages(A)[0]
    tg.heart(row.chat_id, row.message_id, user=6)
    poster.poll_reactions()
    assert hearted_log[-1] == (A, True)


def test_the_heart_stale_column_is_added_to_an_older_state_file(db: sqlite3.Connection):
    db.executescript("DROP TABLE IF EXISTS messages;"
                     "CREATE TABLE messages (chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,"
                     " source TEXT NOT NULL, watch TEXT NOT NULL, item_id TEXT NOT NULL,"
                     " role TEXT NOT NULL, pos INTEGER NOT NULL, photo_url TEXT, text TEXT,"
                     " hearted INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (chat_id, message_id));")
    PostStore(db)
    assert "heart_stale" in {r[1] for r in db.execute("PRAGMA table_info(messages)")}


# ---- Match reason lines on the copy --------------------------------------------------------
def test_copy_post_with_one_watch_shows_the_plain_match_reason_of_an_original():
    shown = copy_post(post(), SOURCE, ("a",), {"a": ("ovp", "„54 cm“")})
    assert shown.match_reason == "🎯 Treffer: ovp · „54 cm“"


def test_copy_post_names_every_watch_it_still_matches_in_the_order_of_the_copy():
    shown = copy_post(post(), SOURCE, ("a", "b"), {"b": ("neu",), "a": ("ovp", "„54 cm“")})
    assert shown.match_reason == "🎯 a: ovp · „54 cm“\n🎯 b: neu"


def test_copy_post_shows_no_line_for_a_watch_without_hits_and_the_plain_line_for_the_last():
    shown = copy_post(post(), SOURCE, ("a", "b"), {"a": (), "b": ("neu",)})
    assert shown.match_reason == "🎯 b: neu"  # two Watches are named: the line says which
    assert copy_post(post(), SOURCE, ("a",), {"a": ("neu",)}).match_reason == "🎯 Treffer: neu"
    assert copy_post(post(), SOURCE, ("a", "b"), {"a": (), "b": ()}).match_reason == ""
    assert copy_post(post(), SOURCE, ("a",), {}).match_reason == ""


def test_copy_post_without_reasons_keeps_the_posts_own_match_reason():
    own = replace(post(), match_reason="🎯 Treffer: x")
    assert copy_post(own, SOURCE, ("a",)).match_reason == "🎯 Treffer: x"


def test_the_copy_shows_a_line_per_watch_and_loses_the_line_of_a_watch_no_longer_matched(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram
):
    original(poster, store, A)
    original(poster, store, B, CHAT - 1)
    copies.sync(ITEM, HEARTED, post(), "", reasons={"a": ("ovp",), "b": ("neu",)})
    sent = [r for r in tg.sent if str(r.chat_id) == str(HEARTED)]
    caption = sent[0].media[0]["caption"]
    assert caption.endswith("https://x/1\n🎯 a: ovp\n🎯 b: neu")
    copies.sync(ITEM, HEARTED, post(), "", reasons={"b": ("neu",)})  # a no longer matches
    edit = [r for r in tg.sent if r.method == "editMessageCaption"][-1]
    assert edit.json is not None and edit.json["caption"].endswith("https://x/1\n🎯 b: neu")
    copies.sync(ITEM, HEARTED, post(), "", reasons={})
    edit = [r for r in tg.sent if r.method == "editMessageCaption"][-1]
    assert edit.json is not None and edit.json["caption"].endswith("https://x/1")


def test_many_watches_near_the_caption_limit_shorten_the_lines_and_never_the_base(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram
):
    original(poster, store, A)
    big = replace(post(), caption="Title\n" + "D" * 700)
    reasons = {f"watch{i}": ("treffer" * 5,) for i in range(20)}
    copies.sync(ITEM, HEARTED, big, "", followed_by=list(reasons), reasons=reasons)
    caption = [r for r in tg.sent if str(r.chat_id) == str(HEARTED)][0].media[0]["caption"]
    assert caption.startswith("Title\n" + "D" * 700 + f"\n🔎 {SOURCE}: a, watch0")
    assert len(caption) <= 1024 and caption.endswith("treffer" * 5 + "…")
    assert "\nhttps://x/1\n🎯 watch0: " in caption and "🎯 watch19" not in caption


def test_a_paused_or_removed_watch_keeps_the_line_the_copy_showed(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram
):
    original(poster, store, A)
    original(poster, store, B, CHAT - 1)
    copies.sync(ITEM, HEARTED, post(), "", reasons={"a": ("ovp", "x1"), "b": ("neu",)})
    # a is paused: only b can be read; a keeps its line, b's changes
    copies.sync(ITEM, HEARTED, post(), "", reasons={"b": ("neu", "alt")}, keep=["a"])
    edit = [r for r in tg.sent if r.method == "editMessageCaption"][-1]
    assert edit.json is not None
    assert edit.json["caption"].endswith("https://x/1\n🎯 a: ovp · x1\n🎯 b: neu · alt")
    # without `keep` a paused Watch loses its line
    copies.sync(ITEM, HEARTED, post(), "", reasons={"b": ("neu", "alt")})
    edit = [r for r in tg.sent if r.method == "editMessageCaption"][-1]
    assert edit.json is not None and edit.json["caption"].endswith("https://x/1\n🎯 b: neu · alt")


def test_the_plain_line_is_used_only_for_one_line_and_one_named_watch(
    copies: HeartedCopies, poster: Poster, store: PostStore, tg: FakeTelegram
):
    original(poster, store, A)
    copies.sync(ITEM, HEARTED, post(), "", reasons={"a": ("ovp",)})
    sent = [r for r in tg.sent if str(r.chat_id) == str(HEARTED)]
    assert sent[0].media[0]["caption"].endswith("https://x/1\n🎯 Treffer: ovp")
    original(poster, store, B, CHAT - 1)  # a second Watch is named now: its line is named too
    copies.sync(ITEM, HEARTED, post(), "", reasons={"a": ("ovp",)})
    edit = [r for r in tg.sent if r.method == "editMessageCaption" and str(r.chat_id) == str(HEARTED)][-1]
    assert edit.json is not None and edit.json["caption"].endswith("https://x/1\n🎯 a: ovp")
    # and a kept plain line moves to the named form
    copies.sync(ITEM, HEARTED, post(), "", reasons={"b": ("neu",)}, keep=["a"])
    edit = [r for r in tg.sent if r.method == "editMessageCaption" and str(r.chat_id) == str(HEARTED)][-1]
    assert edit.json is not None and edit.json["caption"].endswith("🎯 a: ovp\n🎯 b: neu")


def test_bold_markers_become_entities_counted_in_utf16_units():
    from tgpost import bold
    from tgpost.post import entities as bold_entities

    text, entities = bold_entities(f"🎯 Treffer: Bal{bold('anc')}e · {bold('')}x")
    assert text == "🎯 Treffer: Balance · x"
    assert entities == [{"type": "bold", "offset": len("🎯 Treffer: Bal") + 1, "length": 3}]
