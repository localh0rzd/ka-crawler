"""A 💩 on a Watch's Post dismisses the item for that Watch: the Post is deleted, never posted
again; a 💩 on a Hearted copy still only stops following."""

from __future__ import annotations

import sqlite3

import httpx

from tgpost import DISMISSED_TEXT, HeartedCopies, Post, PostKey, Poster, PostStore, forget_watch, rename_watch
from tgpost.testing import TOKEN, FakeClock, FakeTelegram, deleted_messages

from .conftest import SOURCE

CHAT, CHANNEL, GROUP, HEARTED = 111, -1001, -1002, -1003333333333
OTHER_CHAT = 222  # another Watch's chat: an item is posted once per chat
ITEM = "1"
A = PostKey(SOURCE, "a", ITEM)
B = PostKey(SOURCE, "b", ITEM)


def post(n: int = 2) -> Post:
    return Post(tuple(f"https://img.example/p{i}" for i in range(n)), "Title", "body", "https://x/1")


def deleted(tg: FakeTelegram) -> set[tuple[str, int]]:
    return {(str(c), m) for c, m in deleted_messages(tg.sent)}


def poo_count(tg: FakeTelegram, chat: int, message_id: int, hearts: int = 0, poos: int = 1) -> None:
    reactions = ([{"type": {"type": "emoji", "emoji": "💩"}, "total_count": poos}] if poos else [])
    if hearts:
        reactions.append({"type": {"type": "emoji", "emoji": "❤"}, "total_count": hearts})
    tg.queue_update({"message_reaction_count": {
        "chat": {"id": chat}, "message_id": message_id, "reactions": reactions}})


def test_a_poo_count_in_a_channel_deletes_the_post_with_forward_and_description(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    tg.add_channel(CHANNEL, GROUP)
    poster.discover([CHANNEL])
    poster.send_post(CHANNEL, A, Post(("https://img.example/p0",), "Title", "body", "https://x/1"))
    poster.poll_once(0)  # the automatic forward
    rows = store.messages(A)
    album = next(r for r in rows if r.role == "album")
    desc = [r for r in rows if r.role == "desc"]
    forward = store.get_forward(CHANNEL, album.message_id)
    assert desc and forward is not None
    poo_count(tg, CHANNEL, album.message_id)
    poster.poll_reactions()
    assert store.is_dismissed(A) and store.pending_dismissals(SOURCE) == [A]
    assert not deleted(tg)  # recorded only: the Source thread deletes it in its own turn
    poster.end_dismissed(SOURCE)
    assert deleted(tg) == {(str(CHANNEL), album.message_id), (str(GROUP), forward[1]),
                           *((str(r.chat_id), r.message_id) for r in desc)}
    assert store.messages(A) == [] and store.pending_dismissals(SOURCE) == []
    assert store.is_dismissed(A)  # remembered: the item is not posted again
    n = len(tg.sent)
    poster.end_dismissed(SOURCE)
    assert len(tg.sent) == n


def test_a_poo_on_the_forward_in_the_discussion_group_counts(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    tg.add_channel(CHANNEL, GROUP)
    poster.discover([CHANNEL])
    poster.send_post(CHANNEL, A, post(1))
    poster.poll_once(0)
    album = next(r for r in store.messages(A) if r.role == "album")
    forward = store.get_forward(CHANNEL, album.message_id)
    assert forward is not None
    tg.heart(GROUP, forward[1], emoji="💩", user=5)
    poster.poll_reactions()
    assert store.is_dismissed(A)


def test_a_user_poo_in_a_group_dismisses_a_plain_post(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    poster.send_post(CHAT, A, post(2))
    rows = store.messages(A)
    tg.heart(CHAT, rows[1].message_id, emoji="💩", user=5)
    poster.poll_reactions()
    poster.end_dismissed(SOURCE)
    assert deleted(tg) == {(str(CHAT), r.message_id) for r in rows}
    assert store.is_dismissed(A) and store.messages(A) == []


def test_taking_the_poo_off_again_does_not_dismiss(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    poster.send_post(CHAT, A, post(1))
    row = store.messages(A)[0]
    tg.heart(CHAT, row.message_id, emoji="💩", on=False)
    poster.poll_reactions()
    assert not store.is_dismissed(A)


def test_a_poo_on_a_hearted_original_clears_the_hearts_and_stops_its_copy(
    poster: Poster, tg: FakeTelegram, store: PostStore, hearted_log: list[tuple[object, bool]]
):
    poster.send_post(CHAT, A, post())
    first = store.messages(A)[0]
    store.set_hearted(first.chat_id, first.message_id, True)
    copies = HeartedCopies(store, poster, SOURCE)
    assert copies.sync(ITEM, HEARTED, post(), "") is not None
    tg.heart(CHAT, first.message_id, emoji="💩", user=5)
    poster.poll_reactions()
    assert hearted_log == [(A, False)]
    assert not store.is_item_hearted(SOURCE, ITEM) and not store.is_hearted(A)
    assert copies.has_stopped(HEARTED)
    poster.end_dismissed(SOURCE)
    assert store.messages(A) == [] and store.is_dismissed(A)


def test_a_poo_on_a_hearted_copy_only_stops_following(
    poster: Poster, tg: FakeTelegram, store: PostStore, hearted_log: list[tuple[object, bool]]
):
    poster.send_post(CHAT, A, post())
    first = store.messages(A)[0]
    store.set_hearted(first.chat_id, first.message_id, True)
    copies = HeartedCopies(store, poster, SOURCE)
    copy = copies.sync(ITEM, HEARTED, post(), "")
    assert copy is not None
    row = store.messages(copy)[0]
    tg.heart(HEARTED, row.message_id, emoji="💩", user=5)
    poster.poll_reactions()
    assert copies.has_stopped(HEARTED)
    assert not store.is_dismissed(A) and not store.is_dismissed(copy)
    assert store.pending_dismissals(SOURCE) == [] and len(store.messages(A)) == 3


def test_another_watchs_post_of_the_same_item_stays(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    poster.send_post(CHAT, A, post(1))
    poster.send_post(OTHER_CHAT, B, post(1))
    row = store.messages(A)[0]
    tg.heart(CHAT, row.message_id, emoji="💩", user=5)
    poster.poll_reactions()
    poster.end_dismissed(SOURCE)
    assert store.messages(A) == [] and len(store.messages(B)) == 2
    assert store.is_dismissed(A) and not store.is_dismissed(B)


def test_a_heart_on_another_watchs_post_keeps_the_item_hearted_and_its_copy(
    poster: Poster, tg: FakeTelegram, store: PostStore, hearted_log: list[tuple[object, bool]]
):
    poster.send_post(CHAT, A, post(1))
    poster.send_post(OTHER_CHAT, B, post(1))
    for key in (A, B):
        first = store.messages(key)[0]
        store.set_hearted(first.chat_id, first.message_id, True)
    copies = HeartedCopies(store, poster, SOURCE)
    assert copies.sync(ITEM, HEARTED, post(), "") is not None
    tg.heart(CHAT, store.messages(A)[0].message_id, emoji="💩", user=5)
    poster.poll_reactions()
    assert hearted_log == [(A, True)]
    assert store.is_item_hearted(SOURCE, ITEM) and not copies.has_stopped(HEARTED)


def test_an_undeletable_message_shows_the_dismissed_text(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    poster.send_post(CHAT, A, post(1))
    tg.heart(CHAT, store.messages(A)[0].message_id, emoji="💩", user=5)
    poster.poll_reactions()
    tg.tg_script = lambda r, n: httpx.Response(400, json={
        "ok": False, "description": "Bad Request: message can't be deleted for everyone"
    }) if r.method in ("deleteMessage", "deleteMessages") else None
    poster.end_dismissed(SOURCE)
    edits = [r for r in tg.sent if r.method.startswith("editMessage")]
    assert edits and all(DISMISSED_TEXT in str(r.json) for r in edits)
    assert store.messages(A) == [] and store.pending_dismissals(SOURCE) == []


def test_a_failed_delete_stays_pending_for_the_next_call(
    poster: Poster, tg: FakeTelegram, store: PostStore, clock
):
    poster.send_post(CHAT, A, post(1))
    tg.heart(CHAT, store.messages(A)[0].message_id, emoji="💩", user=5)
    poster.poll_reactions()
    tg.tg_script = lambda r, n: httpx.Response(500, json={
        "ok": False, "description": "Internal"}) if r.method in ("deleteMessage", "deleteMessages") else None
    poster.end_dismissed(SOURCE)
    assert store.pending_dismissals(SOURCE) == [A]
    tg.tg_script = lambda r, n: None
    poster.end_dismissed(SOURCE)
    assert store.pending_dismissals(SOURCE) == [] and store.messages(A) == []


def test_removing_or_renaming_a_watch_moves_its_dismissals(db: sqlite3.Connection, store: PostStore):
    store.add_messages(A, [])
    db.execute("INSERT INTO dismissed (source, watch, item_id, done) VALUES "
               "(?, 'a', '1', 1), (?, 'old', '2', 1)", (SOURCE, SOURCE))
    db.execute("INSERT INTO dismissed (source, watch, item_id, done) VALUES (?, 'gone', '3', 1)",
               (SOURCE,))
    rename_watch(db, SOURCE, "old", "new")
    forget_watch(db, SOURCE, "gone")
    forget_watch(db, SOURCE, "a", keep_hearted=True)
    left = {tuple(r) for r in db.execute("SELECT watch, item_id FROM dismissed")}
    assert left == {("new", "2")}


def test_the_dismissed_table_is_added_to_an_older_state_file():
    db = sqlite3.connect(":memory:")
    PostStore(db)
    db.execute("DROP TABLE dismissed")
    store = PostStore(db)
    assert store.pending_dismissals(SOURCE) == []
    assert "done" in {r[1] for r in db.execute("PRAGMA table_info(dismissed)")}


# ---- review fixes -----------------------------------------------------------------------------
def test_a_heart_on_a_dismissed_post_is_ignored_in_a_group(
    poster: Poster, tg: FakeTelegram, store: PostStore, hearted_log: list[tuple[object, bool]]
):
    poster.send_post(CHAT, A, post(1))
    row = store.messages(A)[0]
    tg.heart(CHAT, row.message_id, emoji="💩", user=5)
    poster.poll_reactions()
    tg.heart(CHAT, row.message_id, user=6)
    poster.poll_reactions()
    assert (A, True) not in hearted_log
    assert not store.is_item_hearted(SOURCE, ITEM)
    poster.end_dismissed(SOURCE)
    assert not store.is_item_hearted(SOURCE, ITEM)


def test_a_heart_on_a_dismissed_post_is_ignored_in_a_channel(
    poster: Poster, tg: FakeTelegram, store: PostStore, hearted_log: list[tuple[object, bool]]
):
    tg.add_channel(CHANNEL, GROUP)
    poster.discover([CHANNEL])
    poster.send_post(CHANNEL, A, post(1))
    album = next(r for r in store.messages(A) if r.role == "album")
    poo_count(tg, CHANNEL, album.message_id)
    poster.poll_reactions()
    poo_count(tg, CHANNEL, album.message_id, poos=0)  # the 💩 taken off again
    tg.heart_count(CHANNEL, album.message_id, 1)
    poster.poll_reactions()
    assert (A, True) not in hearted_log and not store.is_item_hearted(SOURCE, ITEM)


def test_finishing_a_dismissal_reports_that_the_item_stopped_being_hearted(
    poster: Poster, store: PostStore, db: sqlite3.Connection, hearted_log: list[tuple[object, bool]]
):
    poster.send_post(CHAT, A, post(1))
    first = store.messages(A)[0]
    store.set_hearted(first.chat_id, first.message_id, True)
    copies = HeartedCopies(store, poster, SOURCE)
    assert copies.sync(ITEM, HEARTED, post(), "") is not None
    # a state from before the fix: dismissed, hearted again while pending
    db.execute("INSERT INTO dismissed (source, watch, item_id) VALUES (?, ?, ?)", (SOURCE, "a", ITEM))
    db.commit()
    poster.end_dismissed(SOURCE)
    assert hearted_log == [(A, False)]
    assert not store.is_item_hearted(SOURCE, ITEM) and copies.has_stopped(HEARTED)


def test_a_poo_on_a_row_from_before_the_total_was_kept_dismisses(
    poster: Poster, tg: FakeTelegram, store: PostStore, db: sqlite3.Connection
):
    tg.add_channel(CHANNEL, GROUP)
    poster.discover([CHANNEL])
    poster.send_post(CHANNEL, A, post(1))
    album = next(r for r in store.messages(A) if r.role == "album")
    db.execute("UPDATE messages SET poo_seen = NULL")  # a row from before the total was kept
    db.commit()
    poo_count(tg, CHANNEL, album.message_id, hearts=1, poos=0)  # no 💩 yet: a ❤ only
    poster.poll_reactions()
    assert not store.is_dismissed(A)
    db.execute("UPDATE messages SET poo_seen = NULL")
    db.commit()
    poo_count(tg, CHANNEL, album.message_id, poos=1)  # unknown total counts as 0
    poster.poll_reactions()
    assert store.is_dismissed(A)


def test_a_dismissal_is_reported_through_on_dismissed(
    tg: FakeTelegram, clock: FakeClock, store: PostStore
):
    seen: list[PostKey] = []
    poster = Poster(tg.client, TOKEN, clock.sleep, clock, store, download=tg.download,
                    on_dismissed=seen.append)
    tg.add_channel(CHANNEL, GROUP)
    poster.discover([CHANNEL])
    poster.send_post(CHANNEL, A, post(1))
    album = next(r for r in store.messages(A) if r.role == "album")
    poo_count(tg, CHANNEL, album.message_id)
    poster.poll_reactions()
    assert seen == [A]
    poo_count(tg, CHANNEL, album.message_id, poos=2)  # already dismissed: no second notice
    poster.poll_reactions()
    assert seen == [A]


def test_a_poo_total_that_falls_and_rises_again_dismisses(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    tg.add_channel(CHANNEL, GROUP)
    poster.discover([CHANNEL])
    poster.send_post(CHANNEL, A, post(1))
    album = next(r for r in store.messages(A) if r.role == "album")
    tg.heart_count(CHANNEL, album.message_id, 1)  # a ❤ only
    poster.poll_reactions()
    assert not store.is_dismissed(A)
    poo_count(tg, CHANNEL, album.message_id)
    poster.poll_reactions()
    assert store.is_dismissed(A)


def test_a_poo_total_that_stays_the_same_still_dismisses(
    poster: Poster, tg: FakeTelegram, store: PostStore, db: sqlite3.Connection
):
    tg.add_channel(CHANNEL, GROUP)
    poster.discover([CHANNEL])
    poster.send_post(CHANNEL, A, post(1))
    album = next(r for r in store.messages(A) if r.role == "album")
    db.execute("UPDATE messages SET poo_seen = 1")  # the 💩 was recorded earlier, nothing rises
    db.commit()
    poo_count(tg, CHANNEL, album.message_id, poos=1)
    poster.poll_reactions()
    assert store.is_dismissed(A)


def test_swallowed_poos_are_dismissed_by_the_repair(
    poster: Poster, tg: FakeTelegram, store: PostStore, db: sqlite3.Connection
):
    hearted_log: list[tuple[PostKey, bool]] = []
    poster._on_hearted = lambda key, hearted: hearted_log.append((key, hearted))  # noqa: SLF001
    tg.add_channel(CHANNEL, GROUP)
    poster.discover([CHANNEL])
    poster.send_post(CHANNEL, A, post(1))
    poster.send_post(CHANNEL, B, post(1))
    album = next(r for r in store.messages(A) if r.role == "album")
    tg.heart_count(CHANNEL, album.message_id, 1)
    poster.poll_reactions()
    assert hearted_log == [(A, True)]
    db.execute("UPDATE messages SET poo_seen = 1 WHERE item_id = ? AND watch = 'a'", (ITEM,))
    db.commit()
    poster.repair_swallowed_poos()
    assert store.is_dismissed(A) and not store.is_dismissed(B)
    assert store.pending_dismissals(SOURCE) == [A]
    assert hearted_log == [(A, True), (A, False)]
    poster.repair_swallowed_poos()  # once is enough: nothing is left to repair
    assert hearted_log == [(A, True), (A, False)]
    poster.end_dismissed(SOURCE)
    assert (str(CHANNEL), album.message_id) in deleted(tg)


def test_the_poo_total_column_is_added_in_place_and_old_rows_are_unknown():
    db = sqlite3.connect(":memory:")
    store = PostStore(db)
    store.add_messages(A, [])
    db.execute("ALTER TABLE messages DROP COLUMN poo_seen")
    store = PostStore(db)
    assert "poo_seen" in {r[1] for r in db.execute("PRAGMA table_info(messages)")}


def test_removing_the_watch_after_a_poo_still_deletes_the_post(
    poster: Poster, tg: FakeTelegram, store: PostStore, db: sqlite3.Connection
):
    poster.send_post(CHAT, A, post(1))
    rows = store.messages(A)
    tg.heart(CHAT, rows[0].message_id, emoji="💩", user=5)
    poster.poll_reactions()
    forget_watch(db, SOURCE, "a")
    db.commit()
    assert len(store.pending_dismissals(SOURCE)) == 1
    poster.end_dismissed(SOURCE)
    assert deleted(tg) == {(str(r.chat_id), r.message_id) for r in rows}
    assert store.pending_dismissals(SOURCE) == []
    assert not store.is_dismissed(A)  # a new Watch of the same name starts clean
