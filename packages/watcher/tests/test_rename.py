"""/rename (ticket 07): all state of a Watch moves in one transaction, the place in the list is
kept, a rename never lands inside a cycle, and nothing is posted again."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from tgpost import PostKey, PostStore, SendProgress, SentMessage
from tgpost.testing import FakeTelegram

from watcher.progress import PostCurrentStatus
from watcher.source import PostCurrent, Rename, StatusMessage
from watcher.state import StateError, rename_watch_state
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_add_edit_real import (
    START, Real, Store as KaStore, World, admin_texts, item, listing_id, posts, stored,
)
from .test_admin import KA, MD, texts
from .test_live import Sources
from .test_orchestrator import ADMIN, CHAT, Running
from .test_pause_remove import seed_mydealz, sections, state_rows


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    return path


def say(tg: FakeTelegram, text: str) -> None:
    tg.message(ADMIN, text)


def names(db: Path) -> list[str]:
    return [w["name"] for w in sections(db)["mydealz"]["watches"]]


def test_rename_moves_every_table_keeps_the_place_and_posts_nothing(tg: FakeTelegram, db: Path):
    seed_mydealz(db, "tech")
    before = state_rows(db, "tech")
    with Running([], tg, db, source_builder=Sources()):
        say(tg, "/rename tech gadgets")
        wait_until(lambda: bool(texts(tg)))
    assert "Renamed 'tech' to 'gadgets'" in texts(tg)[0]
    assert names(db) == ["gadgets", "tv"]  # the place in the list is kept
    keyed = ("watch_row", "md_watches", "md_thread_watch", "md_hearted", "posts", "messages")
    assert not any(state_rows(db, "tech")[k] for k in keyed)
    assert {k: state_rows(db, "gadgets")[k] for k in keyed} == {k: before[k] for k in keyed}
    assert all(before[k] for k in keyed)  # there was state in every table
    assert state_rows(db, "gadgets") == before  # (heart_users and forwards follow message ids)
    assert sections(db)["mydealz"]["watches"][0]["match"] == {"any": ["sony"]}
    assert [r for r in tg.sent if r.method != "sendMessage"
            and r.method not in ("getUpdates", "answerCallbackQuery", "setMyCommands")] == []


def test_a_quoted_name_with_spaces_works_and_a_source_word_disambiguates(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db, source_builder=Sources()):
        say(tg, '/rename mydealz tv "big tv"')
        wait_until(lambda: bool(texts(tg)))
    assert names(db) == ["tech", "big tv"]


def test_rename_onto_an_existing_name_is_refused_and_changes_nothing(tg: FakeTelegram, db: Path):
    seed_mydealz(db, "tv")
    before = (sections(db), state_rows(db, "tv"))
    with Running([], tg, db, source_builder=Sources()):
        say(tg, "/rename tv tech")
        wait_until(lambda: bool(texts(tg)))
    assert "already a Watch 'tech'" in texts(tg)[0]
    assert (sections(db), state_rows(db, "tv")) == before


@pytest.mark.parametrize("command", ["/rename", "/rename tv", "/rename tv a b", "/rename nope x",
                                     '/rename tv "unclosed', "/rename tv tv"])
def test_bad_commands_change_nothing(tg: FakeTelegram, db: Path, command: str):
    before = sections(db)
    with Running([], tg, db, source_builder=Sources()):
        say(tg, command)
        wait_until(lambda: bool(texts(tg)))
    assert sections(db) == before


def test_an_invalid_new_name_is_refused_by_the_parser_and_changes_nothing(
    tg: FakeTelegram, db: Path
):
    before = sections(db)
    with Running([], tg, db, source_builder=Sources()):
        say(tg, "/rename tv ''")
        wait_until(lambda: bool(texts(tg)))
    assert texts(tg)[0].startswith("Not renamed")
    assert sections(db) == before


def test_a_name_in_two_sources_needs_the_source_word(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.upsert_watch("kleinanzeigen", {"name": "tv", "term": "fernseher"})
    with Running([], tg, db, source_builder=Sources()):
        say(tg, "/rename tv screen")
        wait_until(lambda: bool(texts(tg)))
        assert "several Sources" in texts(tg)[0]
        say(tg, "/rename kleinanzeigen tv screen")
        wait_until(lambda: len(texts(tg)) == 2)
    assert names(db) == ["tech", "tv"]
    assert [w["name"] for w in sections(db)["kleinanzeigen"]["searches"]] == ["rad", "screen"]


def test_rename_while_the_source_runs_is_applied_between_cycles(tg: FakeTelegram, db: Path):
    seed_mydealz(db, "tv")
    release = threading.Event()
    src = FakeSource("mydealz", on_poll=lambda s: release.wait(10))
    try:
        with Running([src], tg, db, source_builder=Sources()):  # type: ignore[list-item]
            wait_until(lambda: src.in_poll)
            say(tg, "/rename tv television")
            wait_until(lambda: bool(texts(tg)))
            assert "after the current cycle" in texts(tg)[0]
            assert state_rows(db, "tv")["md_watches"] == 1  # the cycle is not interrupted
            release.set()
            wait_until(lambda: any(c == [Rename("tv", "television")] for _, c in src.applied))
    finally:
        release.set()
    [(section, _)] = [a for a in src.applied if a[1] == [Rename("tv", "television")]]
    assert [w["name"] for w in section["watches"]] == ["tech", "television"]
    assert state_rows(db, "television")["md_watches"] == 1
    assert not any(state_rows(db, "tv")[k] for k in ("watch_row", "md_watches", "posts"))
    assert not src.applied_during_poll


def test_a_failed_rename_rolls_back_every_table(db: Path, monkeypatch: Any):
    seed_mydealz(db, "tv")
    import md_crawler.store as md_store
    before = (sections(db), state_rows(db, "tv"))

    def boom(*args: Any) -> None:  # the last table to move fails
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(md_store, "rename_mydealz_watch", boom)
    with pytest.raises(sqlite3.OperationalError):
        rename_watch_state(db, "mydealz", "tv", "television")
    assert (sections(db), state_rows(db, "tv")) == before


def test_rename_state_refuses_a_taken_name_and_a_missing_watch(db: Path):
    with pytest.raises(StateError):
        rename_watch_state(db, "mydealz", "tv", "tech")
    with pytest.raises(StateError):
        rename_watch_state(db, "mydealz", "nope", "x")
    assert names(db) == ["tech", "tv"]


def test_changes_before_a_rename_reach_the_session_in_order_and_once(
    tg: FakeTelegram, db: Path
):
    src = FakeSource("mydealz")
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        wait_until(lambda: src.polls >= 1)
        run.orchestrator.changed("mydealz", PostCurrent("tv"), Rename("tv", "television"))
        wait_until(lambda: any(Rename("tv", "television") in c for _, c in src.applied))
    delivered = [c for _, changes in src.applied for c in changes]
    assert delivered == [PostCurrent("tv"), Rename("tv", "television")]  # in order, once


def test_the_sessions_move_a_pending_post_current_with_a_rename_and_drop_it_with_a_removal():
    from watcher import kleinanzeigen, mydealz

    for module in (mydealz, kleinanzeigen):
        session = module._Session.__new__(module._Session)  # noqa: SLF001
        state = type("S", (), {"post_current": {"tv"},
                               "searches": {}})()
        status = PostCurrentStatus()
        status.request("tv", StatusMessage(ADMIN, 7))
        session._schedule = type("Sch", (), {"state": state, "status": status})()  # type: ignore[attr-defined]
        session._source = type("Src", (), {"status": status})()  # type: ignore[attr-defined]
        session._state = state  # type: ignore[attr-defined]
        session._move_state("tv", "television")
        assert state.post_current == {"television"}
        assert status.pending("television") and not status.pending("tv")  # the target follows
        session._move_state("television", None)
        assert state.post_current == set()
        assert not status.pending("television")  # and goes with a removal


@pytest.fixture
def world() -> Any:
    w = World()
    w.set_search(item("no_photos"), item("private_vb"))
    return w


@pytest.fixture
def real_db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": START})
    return path


def _hearted(db: Path) -> bool:
    con = sqlite3.connect(db)
    try:
        return bool(con.execute("SELECT 1 FROM heart_users").fetchone())
    finally:
        con.close()


def test_real_source_a_heart_on_an_old_post_reaches_the_renamed_watch_without_reposting(
    world: Any, real_db: Path
):
    db = real_db
    ad = listing_id("no_photos")
    with Real(world, db) as r:
        wait_until(lambda: r.polled("rad"))
        with KaStore(db) as s:  # a listing with a Post, as the Source would have left it
            s.save("rad", ad, teaser_hash="h", desc_hash="d", matched=True, notified=True)
        con = sqlite3.connect(db)
        PostStore(con).save_progress(
            PostKey("kleinanzeigen", "rad", ad),
            SendProgress(True, 1, (), (SentMessage(CHAT, 501, "header", 0),)))
        con.close()
        sent_before = len(posts(world))
        r.world.message(ADMIN, "/rename rad gravel")  # answered, and noticed by the Source
        wait_until(lambda: any("gravel" in t and "enamed" in t for t in admin_texts(world)))
        wait_until(lambda: [w["name"] for w in stored(db)["kleinanzeigen"]["searches"]]
                   == ["gravel"])
        world.heart(CHAT, 501)  # a heart on the Post of the old name
        wait_until(lambda: _hearted(db))  # the listener has recorded it
        # the Source moves the schedule to the new name when it applies the rename, later than
        # the Orchestrator stores it: setting it before would be overwritten by the moved one
        wait_until(lambda: "rad" not in r.source._state.searches)  # noqa: SLF001
        r.source._state.for_search("gravel").next_due = 0.0  # the schedule moved with the name
        r.source._state.hearted.next_due = 0.0  # Hearted listings are re-checked on their own
        r.running.orchestrator.changed("kleinanzeigen")  # next cycle now
        wait_until(lambda: any(q.method in ("editMessageText", "editMessageCaption")
                               and (q.json or {}).get("message_id") == 501 for q in world.sent))
        # the edit is the proof that the heart made the listing watched under the new name
        with KaStore(db) as s:
            rec = s.get("gravel", ad)
            assert rec is not None and rec.notified
            assert s.get("rad", ad) is None
        time.sleep(0.2)
    sends = [q for q in posts(world)[sent_before:] if q.method.startswith("send")]
    # nothing is posted again (the listing is gone: only its Change notice is a send)
    assert [q for q in sends if "reply_parameters" not in (q.json or {})] == []
