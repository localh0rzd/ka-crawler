"""Fixes from the review of the Admin chat: a Reseed that no session applies, a Reseed behind a
pending Rename, a quiet flag that survives a restart."""

from __future__ import annotations

import threading
from contextlib import closing
from pathlib import Path

import pytest
from ka_crawler.store import Store as KaStore
from md_crawler.store import Store as MdStore
from tgpost.testing import FakeTelegram

from watcher.source import PostCurrent, Reseed, Rename
from watcher.testing import FakeSession, FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import KA, MD, texts
from .test_live import Sources
from .test_orchestrator import ADMIN, Running
from .test_pause_remove import seed_mydealz


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    return path


def seeded_and_quiet(db: Path, name: str = "tv") -> tuple[bool, bool]:
    with closing(MdStore(db)) as store:
        return store.is_seeded(name), store.is_quiet(name)


def test_a_reseed_for_a_source_that_is_off_is_done_on_the_state_file(tg: FakeTelegram, db: Path):
    seed_mydealz(db, "tv")
    with WatchStore(db) as store:
        store.set_enabled("mydealz", False)
    with Running([], tg, db, source_builder=Sources()) as run:
        assert run.orchestrator.ready.wait(5)
        run.orchestrator.changed("mydealz", Reseed("tv"))
    assert seeded_and_quiet(db) == (False, True)  # switching on later seeds it silently


def test_a_reseed_that_reaches_a_stopping_source_is_done_when_its_thread_ends(
    tg: FakeTelegram, db: Path
):
    seed_mydealz(db, "tv")
    src = FakeSource("mydealz")
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        wait_until(lambda: src.polls >= 1)
        with WatchStore(db) as store:
            store.set_enabled("mydealz", False)
        run.orchestrator.changed("mydealz", Reseed("tv"))
        wait_until(lambda: not run.orchestrator.is_running("mydealz"))
    assert seeded_and_quiet(db) == (False, True)


def test_a_reseed_with_every_watch_paused_is_done_on_the_state_file(tg: FakeTelegram, db: Path):
    seed_mydealz(db, "tv", hearted=False)
    src = FakeSource("mydealz")
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        wait_until(lambda: src.polls >= 1)
        with WatchStore(db) as store:
            store.set_paused("mydealz", "tv", True)
            store.set_paused("mydealz", "tech", True)
        run.orchestrator.changed("mydealz", Reseed("tv"))
        wait_until(lambda: not run.orchestrator.is_running("mydealz"))
    assert seeded_and_quiet(db) == (False, True)


def test_a_reseed_of_a_watch_that_is_gone_is_ignored(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.set_enabled("mydealz", False)
    with Running([], tg, db, source_builder=Sources()) as run:
        assert run.orchestrator.ready.wait(5)
        run.orchestrator.changed("mydealz", Reseed("nothing"))
    with closing(MdStore(db)) as store:
        assert not store.is_quiet("nothing")


def test_the_quiet_flag_is_stored_with_the_reseed_and_ends_with_the_seeding(tmp_path: Path):
    path = tmp_path / "s.db"
    with closing(MdStore(path)) as md, closing(KaStore(path)) as ka:
        md.mark_seeded("w")
        ka.mark_seeded("s")
        md.reseed("w")
        ka.reseed("s")
    with closing(MdStore(path)) as md, closing(KaStore(path)) as ka:  # a restart
        assert md.is_quiet("w") and ka.is_quiet("s")
        md.mark_seeded("w")
        ka.mark_seeded("s")
        assert not md.is_quiet("w") and not ka.is_quiet("s")


def delivered(src: FakeSource) -> list[object]:
    return [c for _, changes in src.applied for c in changes]


def test_a_change_queued_behind_a_rename_follows_the_new_name(tg: FakeTelegram, db: Path):
    seed_mydealz(db, "tv")
    gate = threading.Event()
    entered = threading.Event()

    def hold(session: FakeSession) -> None:
        entered.set()
        gate.wait(5)

    src = FakeSource("mydealz", on_poll=hold)
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        assert entered.wait(5)  # the cycle runs: nothing is applied inside it
        run.orchestrator.changed("mydealz", Rename("tv", "television"))
        run.orchestrator.changed("mydealz", Reseed("tv"), PostCurrent("tv"))  # old name, edited
        gate.set()
        wait_until(lambda: PostCurrent("television") in delivered(src))
    assert Reseed("television") in delivered(src)
    assert Reseed("tv") not in delivered(src) and PostCurrent("tv") not in delivered(src)


def test_changes_after_a_rename_in_one_call_follow_the_new_name_offline(
    tg: FakeTelegram, db: Path
):
    seed_mydealz(db, "tv")
    with WatchStore(db) as store:
        store.set_enabled("mydealz", False)
    with Running([], tg, db, source_builder=Sources()) as run:
        assert run.orchestrator.ready.wait(5)
        run.orchestrator.changed("mydealz", Rename("tv", "television"), Reseed("tv"))
    assert seeded_and_quiet(db, "television") == (False, True)
    assert seeded_and_quiet(db, "tv") == (False, False)


def test_an_admin_chat_id_given_as_a_numeric_string_is_the_admin_chat(
    tg: FakeTelegram, db: Path
):
    from .test_admin import texts
    from .test_orchestrator import ADMIN

    with Running([], tg, db, admin=str(ADMIN), source_builder=Sources()):
        tg.message(ADMIN, "/list")
        wait_until(lambda: bool(texts(tg)))


def test_a_channel_name_as_the_admin_chat_warns_that_commands_are_disabled(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    from watcher.listener import numeric_chat_id

    assert numeric_chat_id(" -100123 ") == -100123 and numeric_chat_id(7) == 7
    assert numeric_chat_id("@mychannel") is None and numeric_chat_id(None) is None
    with caplog.at_level("WARNING"):
        with Running([], tg, db, admin="@mychannel", source_builder=Sources()) as run:
            assert run.orchestrator.ready.wait(5)
    assert any("DISABLED" in r.getMessage() and "@mychannel" in r.getMessage()
               for r in caplog.records)


def test_nothing_talks_to_telegram_or_opens_the_store_inside_the_runners_lock(
    tg: FakeTelegram, db: Path, monkeypatch: pytest.MonkeyPatch
):
    """A warning can sleep on a 429 and opening the WatchStore can wait on a busy database:
    neither may block `is_running`, `check_watch` and the other Source threads meanwhile."""
    from watcher import orchestrator as orch_module
    from watcher.watchstore import WatchStore as Real

    seen: list[bool] = []
    src = FakeSource("mydealz")
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        o = run.orchestrator
        assert o.ready.wait(5)
        original = o._tell_admin  # noqa: SLF001

        def watching(text: str, *, warning: bool = True) -> bool:
            seen.append(o._runners_lock.locked())  # noqa: SLF001
            return original(text, warning=warning)

        class Opening(Real):
            def __init__(self, path: Path | str) -> None:
                seen.append(o._runners_lock.locked())  # noqa: SLF001
                super().__init__(path)

        monkeypatch.setattr(o, "_tell_admin", watching)
        monkeypatch.setattr(orch_module, "WatchStore", Opening)
        with Real(db) as store:
            store.set_enabled("mydealz", False)
        o.changed("mydealz", Rename("nothing", "else"))  # stops the thread; the rename fails
        wait_until(lambda: not o.is_running("mydealz"))
        wait_until(lambda: any("did not work" in t for t in texts(tg)))
    assert seen and not any(seen)


def test_help_says_where_import_replace_removes(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=Sources()):
        tg.message(ADMIN, "/help")
        wait_until(lambda: bool(texts(tg)))
    assert "replace also removes the Watches the file lacks, in the Sources it contains" in texts(tg)[0]
