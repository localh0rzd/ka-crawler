"""Pause, resume and remove (ticket 06): the buttons on a shown Watch, what they do to a running
Source and to the state file."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from ka_crawler.store import Store as KaStore
from md_crawler.store import Store as MdStore
from tgpost import PostKey, PostStore, SendProgress, SentMessage, removed_watch
from tgpost.testing import FakeTelegram

from watcher.adminchat import encode_callback, watch_token
from watcher.menu import menu_button
from watcher.source import Forget
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import KA, MD, buttons, by_method, texts
from .test_live import Sources
from .test_orchestrator import ADMIN, CHAT, Running


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    return path


def press(tg: FakeTelegram, verb: str, source: str, name: str, query: str = "q1") -> None:
    tg.press(ADMIN, encode_callback(verb, source, watch_token(name)), query_id=query)


def sections(db: Path) -> dict[str, Any]:
    with WatchStore(db) as store:
        return store.all_sections()


def seed_mydealz(db: Path, name: str, *, hearted: bool = True) -> None:
    """State of a Watch that has run: seen Threads, a Post with its messages, a heart (without
    `hearted`: the Post carries none, so nothing follows the Thread)."""
    with closing(MdStore(db)) as store:
        store.mark_seeded(name)
        store.record(name, "t1", matched=True, notified=True)
        if hearted:
            store.on_hearted(PostKey("mydealz", name, "t1"), True)
    con = sqlite3.connect(db)
    posts = PostStore(con)
    key = PostKey("mydealz", name, "t1")
    posts.save_progress(key, SendProgress(True, 1, (), (SentMessage(CHAT, 701, "header", 0),)))
    if hearted:
        posts.set_user_heart(CHAT, 701, 3, True)
    posts.save_forward(CHAT, 701, 88, 9001)
    other = PostKey("mydealz", "other", "t9")
    posts.save_progress(other, SendProgress(True, 1, (), (SentMessage(CHAT, 702, "header", 0),)))
    con.close()


def state_rows(db: Path, name: str) -> dict[str, int]:
    con = sqlite3.connect(db)
    try:
        def count(sql: str, *args: str) -> int:
            return int(con.execute(sql, args).fetchone()[0])
        return {
            "watch_row": count("SELECT COUNT(*) FROM watches WHERE name = ?", name),
            "md_watches": count("SELECT COUNT(*) FROM md_watches WHERE watch_name = ?", name),
            "md_thread_watch": count(
                "SELECT COUNT(*) FROM md_thread_watch WHERE watch_name = ?", name),
            "md_hearted": count(
                "SELECT COUNT(*) FROM md_hearted h WHERE EXISTS (SELECT 1 FROM md_thread_watch w "
                "WHERE w.thread_id = h.thread_id AND w.watch_name = ?)", name),
            "posts": count("SELECT COUNT(*) FROM posts WHERE watch = ?", name),
            "messages": count("SELECT COUNT(*) FROM messages WHERE watch = ?", name),
            "heart_users": count("SELECT COUNT(*) FROM heart_users WHERE message_id = 701"),
            "forwards": count("SELECT COUNT(*) FROM forwards WHERE channel_msg_id = 701"),
        }
    finally:
        con.close()


def followed_threads(db: Path) -> list[str]:
    con = sqlite3.connect(db)
    try:
        return [r[0] for r in con.execute(
            "SELECT thread_id FROM md_hearted WHERE hearted = 1 AND stopped = 0")]
    finally:
        con.close()


# ---- pause / resume --------------------------------------------------------------------------
def test_list_marks_paused_watches_and_the_card_offers_pause_resume_and_remove(
    tg: FakeTelegram, db: Path
):
    with WatchStore(db) as store:
        store.set_paused("mydealz", "tv", True)
    with closing(MdStore(db)) as md:
        md.mark_seeded("tv")  # it has run before: Resume, not Start
    with Running([], tg, db, source_builder=Sources()):
        tg.message(ADMIN, "/list")
        wait_until(lambda: len(texts(tg)) == 1)
        tg.press(ADMIN, menu_button("wc", "mydealz", watch_token("tv")), query_id="a")
        tg.press(ADMIN, menu_button("wc", "mydealz", watch_token("tech")), query_id="b")
        tg.press(ADMIN, menu_button("wm", "mydealz", watch_token("tech")), query_id="c")
        wait_until(lambda: len(by_method(tg, "editMessageText")) == 3)
    [listed] = by_method(tg, "sendMessage")
    assert "mydealz: 2 Watches, 1 paused" in listed.text
    assert ("md · tv ⏸", menu_button("wc", "mydealz", watch_token("tv"))) in buttons(listed)
    assert ("md · tech", menu_button("wc", "mydealz", watch_token("tech"))) in buttons(listed)
    shown_tv, shown_tech, more = by_method(tg, "editMessageText")
    tv_labels = [label for label, _ in buttons(shown_tv)]
    assert {"Resume", "Post current matches", "Chat"} <= set(tv_labels)
    assert "Pause" in [label for label, _ in buttons(shown_tech)]
    assert "⏸ paused" in shown_tv.text and "paused" not in shown_tech.text
    assert ("Remove", menu_button("rm", "mydealz", watch_token("tech"))) in buttons(more)


def test_a_paused_watch_is_not_given_to_the_running_source_and_resume_gives_it_back(
    tg: FakeTelegram, db: Path
):
    src = FakeSource("mydealz")
    with Running([src], tg, db, source_builder=Sources()):  # type: ignore[list-item]
        wait_until(lambda: src.polls >= 1)
        press(tg, "pause", "mydealz", "tv")
        wait_until(lambda: len(src.applied) == 1)
        [(section, changes)] = src.applied
        assert [w["name"] for w in section["watches"]] == ["tech"] and changes == []
        press(tg, "resume", "mydealz", "tv", "q2")
        wait_until(lambda: len(src.applied) == 2)
    section, changes = src.applied[1]
    assert [w["name"] for w in section["watches"]] == ["tech", "tv"]
    assert changes == []  # no Reseed: it continues
    assert "Paused 'tv'" in texts(tg)[0] and "without seeding again" in texts(tg)[1]


def test_pausing_survives_a_restart_and_a_source_with_only_paused_watches_does_not_run(
    tg: FakeTelegram, db: Path
):
    sources = Sources()
    with Running([], tg, db, source_builder=sources):
        press(tg, "pause", "kleinanzeigen", "rad")
        wait_until(lambda: bool(texts(tg)))
    with WatchStore(db) as store:
        assert store.paused_names("kleinanzeigen") == {"rad"}
        assert store.enabled_sections().get("kleinanzeigen", {}).get("searches") == []
        assert store.all_sections()["kleinanzeigen"]["searches"] == KA["searches"]
    with Running([], tg, db, source_builder=sources) as run:
        press(tg, "resume", "kleinanzeigen", "rad", "q2")
        wait_until(lambda: run.orchestrator.is_running("kleinanzeigen"))
    with WatchStore(db) as store:
        assert store.paused_names("kleinanzeigen") == set()


def test_the_last_active_watch_paused_stops_the_source_and_resume_starts_it(
    tg: FakeTelegram, db: Path
):
    src = FakeSource("kleinanzeigen")
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        wait_until(lambda: src.polls >= 1)
        press(tg, "pause", "kleinanzeigen", "rad")
        wait_until(lambda: not run.orchestrator.is_running("kleinanzeigen"))
        press(tg, "resume", "kleinanzeigen", "rad", "q2")
        wait_until(lambda: run.orchestrator.is_running("kleinanzeigen"))


def test_hearts_on_the_posts_of_a_paused_watch_are_still_recorded(tg: FakeTelegram, db: Path):
    seed_mydealz(db, "tv")
    src = FakeSource("mydealz")
    with Running([src], tg, db, source_builder=Sources()):  # type: ignore[list-item]
        press(tg, "pause", "mydealz", "tv")
        wait_until(lambda: len(src.applied) == 1)
        tg.heart(CHAT, 701, on=False, user=3)  # the heart of user 3 on the Post of 'tv' goes
        wait_until(lambda: bool(src.hearts))
    assert src.hearts[0].key == PostKey("mydealz", "tv", "t1") and not src.hearts[0].hearted
    con = sqlite3.connect(db)
    assert con.execute("SELECT hearted FROM messages WHERE message_id = 701").fetchone() == (0,)


def test_pause_twice_and_a_vanished_watch_say_so(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=Sources()):
        press(tg, "pause", "mydealz", "tv")
        press(tg, "pause", "mydealz", "tv", "q2")
        press(tg, "pause", "mydealz", "gone", "q3")
        press(tg, "resume", "mydealz", "gone", "q4")
        wait_until(lambda: len(texts(tg)) == 4)
    assert "already paused" in texts(tg)[1]
    assert texts(tg)[2:] == ["That Watch no longer exists."] * 2


def test_post_current_matches_waits_for_the_resume(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.set_paused("mydealz", "tv", True)
    src = FakeSource("mydealz")
    with Running([src], tg, db, source_builder=Sources()):  # type: ignore[list-item]
        press(tg, "postnow", "mydealz", "tv")
        wait_until(lambda: bool(texts(tg)))
    assert "paused" in texts(tg)[0] and not src.applied


# ---- remove ----------------------------------------------------------------------------------
def test_remove_asks_first_and_cancel_changes_nothing(tg: FakeTelegram, db: Path):
    seed_mydealz(db, "tv")
    before = (sections(db), state_rows(db, "tv"))
    with Running([], tg, db, source_builder=Sources()):
        press(tg, "remove", "mydealz", "tv")
        wait_until(lambda: len(texts(tg)) == 1)
        [(confirm, yes), (cancel, no)] = buttons(by_method(tg, "sendMessage")[0])
        assert (confirm, cancel) == ("Confirm", "Cancel")
        assert sections(db) == before[0]  # asking changes nothing
        tg.press(ADMIN, no, query_id="n")
        wait_until(lambda: bool(by_method(tg, "deleteMessage")))
        wait_until(lambda: len(by_method(tg, "answerCallbackQuery")) == 2)
    assert by_method(tg, "answerCallbackQuery")[-1].json == {
        "callback_query_id": "n", "text": "Cancelled; nothing was changed."}
    assert (sections(db), state_rows(db, "tv")) == before  # the confirmation message is gone
    assert not [r for r in tg.sent if r.method == "editMessageText"]


def test_confirmed_remove_deletes_the_watch_and_all_its_state_but_no_telegram_message(
    tg: FakeTelegram, db: Path
):
    seed_mydealz(db, "tv")
    assert all(state_rows(db, "tv").values())  # there is state in every table
    with Running([], tg, db, source_builder=Sources()):
        press(tg, "rmyes", "mydealz", "tv")
        wait_until(lambda: bool(texts(tg)))
    assert "Removed 'tv'" in texts(tg)[0]
    rows = state_rows(db, "tv")
    assert not any(rows[k] for k in ("watch_row", "md_watches", "md_thread_watch"))
    # the Thread is Hearted: it stays followed, with its Message map, hearts and forwards
    # (filed under a reserved name no Watch can have)
    assert [rows[k] for k in ("posts", "messages")] == [0, 0]
    kept = state_rows(db, removed_watch("tv"))
    assert [kept[k] for k in ("posts", "messages", "heart_users", "forwards")] == [1, 1, 1, 1]
    assert followed_threads(db) == ["t1"]
    assert [w["name"] for w in sections(db)["mydealz"]["watches"]] == ["tech"]
    # the other Watch's Post is untouched
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM messages WHERE watch = 'other'").fetchone() == (1,)
    assert not [r for r in tg.sent if r.method not in (
        "sendMessage", "getUpdates", "answerCallbackQuery", "setMyCommands")]


def test_removing_a_watch_without_hearted_items_deletes_everything_it_stored(
    tg: FakeTelegram, db: Path
):
    seed_mydealz(db, "tv", hearted=False)
    with Running([], tg, db, source_builder=Sources()):
        press(tg, "rmyes", "mydealz", "tv")
        wait_until(lambda: bool(texts(tg)))
    assert not any(state_rows(db, "tv").values())
    assert followed_threads(db) == []


def test_the_removal_confirmation_names_how_many_hearted_items_stay_followed(
    tg: FakeTelegram, db: Path
):
    seed_mydealz(db, "tv")
    with Running([], tg, db, source_builder=Sources()):
        press(tg, "remove", "mydealz", "tv")
        wait_until(lambda: bool(texts(tg)))
    assert "1 Hearted item stays followed" in texts(tg)[0]


def test_the_removal_confirmation_of_a_watch_without_hearted_items_says_nothing_of_them(
    tg: FakeTelegram, db: Path
):
    seed_mydealz(db, "tv", hearted=False)
    with Running([], tg, db, source_builder=Sources()):
        press(tg, "remove", "mydealz", "tv")
        wait_until(lambda: bool(texts(tg)))
    assert "Hearted" not in texts(tg)[0]


def test_remove_while_the_source_runs_is_done_between_cycles_and_it_is_told(
    tg: FakeTelegram, db: Path
):
    seed_mydealz(db, "tv")
    release = threading.Event()
    src = FakeSource("mydealz", on_poll=lambda s: release.wait(10))
    try:
        with Running([src], tg, db, source_builder=Sources()):  # type: ignore[list-item]
            wait_until(lambda: src.in_poll)
            press(tg, "rmyes", "mydealz", "tv")
            wait_until(lambda: bool(texts(tg)))
            assert "as soon as the current cycle" in texts(tg)[0]
            assert state_rows(db, "tv")["md_watches"] == 1  # the cycle is not interrupted
            release.set()
            wait_until(lambda: any(c == [Forget("tv")] for _, c in src.applied))
            wait_until(lambda: len(texts(tg)) == 2)
    finally:
        release.set()
    [(section, _)] = [a for a in src.applied if a[1] == [Forget("tv")]]
    assert [w["name"] for w in section["watches"]] == ["tech"]
    assert not any(state_rows(db, "tv")[k] for k in ("watch_row", "md_watches", "md_thread_watch"))
    assert followed_threads(db) == ["t1"]
    assert texts(tg)[1] == "mydealz: removed 'tv' and its state."
    assert not src.applied_during_poll


def test_removing_the_last_watch_stops_the_source_and_deletes_its_state(
    tg: FakeTelegram, db: Path
):
    with closing(KaStore(db)) as store:
        store.mark_seeded("rad")
        store.save("rad", "1", teaser_hash="x", desc_hash=None, matched=None, notified=False)
    src = FakeSource("kleinanzeigen")
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        wait_until(lambda: src.polls >= 1)
        press(tg, "rmyes", "kleinanzeigen", "rad")
        wait_until(lambda: not run.orchestrator.is_running("kleinanzeigen"))
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM searches").fetchone() == (0,)
    assert con.execute("SELECT COUNT(*) FROM listings").fetchone() == (0,)
    assert sections(db)["kleinanzeigen"]["searches"] == []


def seed_hearted_listing(db: Path) -> None:
    with closing(KaStore(db)) as store:
        store.mark_seeded("rad")
        store.save("rad", "1", teaser_hash="x", desc_hash=None, matched=True, notified=True)
        store.set_watched("1", True)


def test_removing_the_last_watch_keeps_the_source_running_while_hearted_items_are_followed(
    tg: FakeTelegram, db: Path
):
    seed_hearted_listing(db)
    src = FakeSource("kleinanzeigen")
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        wait_until(lambda: src.polls >= 1)
        press(tg, "rmyes", "kleinanzeigen", "rad")
        wait_until(lambda: sections(db)["kleinanzeigen"]["searches"] == [])
        run.orchestrator.ready.wait(5)
        assert run.orchestrator.is_running("kleinanzeigen")  # it still re-checks the item
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM searches").fetchone() == (0,)
    assert con.execute("SELECT COUNT(*) FROM ka_hearted").fetchone() == (1,)
    assert con.execute("SELECT COUNT(*) FROM listings").fetchone() == (1,)


def test_the_kleinanzeigen_removal_confirmation_names_the_hearted_items_that_stay(
    tg: FakeTelegram, db: Path
):
    seed_hearted_listing(db)
    with Running([], tg, db, source_builder=Sources()):
        press(tg, "remove", "kleinanzeigen", "rad")
        wait_until(lambda: bool(texts(tg)))
    assert "1 Hearted item stays followed" in texts(tg)[0]


def test_a_watch_added_again_after_a_remove_is_a_first_run(tg: FakeTelegram, db: Path):
    seed_mydealz(db, "tv")
    with Running([], tg, db, source_builder=Sources()):
        press(tg, "rmyes", "mydealz", "tv")
        wait_until(lambda: bool(texts(tg)))
    with closing(MdStore(db)) as store:
        assert not store.is_seeded("tv") and not store.handled("tv", "t1")


def test_a_failed_removal_changes_nothing_and_warns(tg: FakeTelegram, db: Path, monkeypatch: Any):
    import watcher.orchestrator as orch

    def boom(*args: Any) -> None:
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(orch, "forget_watch_state", boom)
    with Running([], tg, db, source_builder=Sources()):
        press(tg, "rmyes", "mydealz", "tv")
        wait_until(lambda: len(texts(tg)) == 1)
    assert len(texts(tg)) == 1  # the warning says it; no "Removed" on top
    assert "did not work" in texts(tg)[0] and "Nothing was changed" in texts(tg)[0]
    assert [w["name"] for w in sections(db)["mydealz"]["watches"]] == ["tech", "tv"]


def seed_stopped_copy(db: Path, chat_id: int) -> None:
    """A Hearted copy of an item that is no longer followed: it was stopped (💩) and is still to
    be ended in `chat_id`."""
    con = sqlite3.connect(db)
    PostStore(con)  # creates the tables
    con.execute(
        "INSERT INTO hearted_copies (source, item_id, chat_id, watches, marked, done, stopped) "
        "VALUES ('kleinanzeigen', '1', ?, '[\"rad\"]', '[]', 1, 1)", (chat_id,))
    con.commit()
    con.close()


def set_hearted_chat(db: Path, chat_id: int) -> None:
    with WatchStore(db) as store:
        store.set_chat_setting("hearted_chat_id", chat_id)


def test_a_source_with_no_watch_and_nothing_followed_has_no_work(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=Sources()) as run:
        assert not run.orchestrator._has_work("kleinanzeigen", {"searches": []})  # noqa: SLF001


def test_a_source_keeps_running_while_a_stopped_copy_in_the_hearted_chat_is_to_end(
    tg: FakeTelegram, db: Path
):
    set_hearted_chat(db, -1003333333333)
    seed_stopped_copy(db, -1003333333333)
    with Running([], tg, db, source_builder=Sources()) as run:
        assert run.orchestrator._has_work("kleinanzeigen", {"searches": []})  # noqa: SLF001
        assert not run.orchestrator._has_work("mydealz", {"watches": []})  # noqa: SLF001


def test_a_stopped_copy_in_a_former_hearted_chat_is_no_work(tg: FakeTelegram, db: Path):
    set_hearted_chat(db, -1003333333333)
    seed_stopped_copy(db, -1005555555555)  # nothing touches it any more
    with Running([], tg, db, source_builder=Sources()) as run:
        assert not run.orchestrator._has_work("kleinanzeigen", {"searches": []})  # noqa: SLF001


def test_removing_the_last_watch_keeps_the_source_running_while_a_stopped_copy_is_to_end(
    tg: FakeTelegram, db: Path
):
    with closing(KaStore(db)) as store:
        store.mark_seeded("rad")
        store.save("rad", "1", teaser_hash="x", desc_hash=None, matched=True, notified=True)
    set_hearted_chat(db, -1003333333333)
    seed_stopped_copy(db, -1003333333333)
    src = FakeSource("kleinanzeigen")
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        wait_until(lambda: src.polls >= 1)
        press(tg, "rmyes", "kleinanzeigen", "rad")
        wait_until(lambda: sections(db)["kleinanzeigen"]["searches"] == [])
        run.orchestrator.ready.wait(5)
        assert run.orchestrator.is_running("kleinanzeigen")  # it still has the copy to end
