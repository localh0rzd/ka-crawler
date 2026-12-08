"""Live changes: a Source applies a changed section between cycles, a Source switched on is
started (its chat check and `prepare` first), one switched off stops after its cycle. Seen
through a running Orchestrator with fake Sources, and through the Admin chat commands."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from md_crawler.testing import FakeMydealz
from tgpost import ChatUse
from tgpost.testing import FakeTelegram
from watchconfig import ConfigError

from watcher.kleinanzeigen import KleinanzeigenSource
from watcher.mydealz import MydealzSource
from watcher.adminchat import encode_callback
from watcher.config import parse_config, parse_source
from watcher.source import PostCurrent, Reseed, Source, SourceContext
from watcher.testing import FakeSession, FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import MD, buttons, by_method, texts
from .test_orchestrator import ADMIN, Running

CONFIG = parse_config({"telegram": {"default_chat_id": 5, "admin_chat_id": ADMIN}}, {},
                      require_token=False)
KA = {"searches": [{"name": "rad", "term": "rennrad"}]}


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"mydealz": MD})
    return path


class Sources:
    """A `source_builder` that parses with the real parser and hands out FakeSources."""

    def __init__(self, **kwargs: Any) -> None:
        self.made: dict[str, FakeSource] = {}
        self.kwargs = kwargs

    def __call__(self, name: str, section: Mapping[str, Any]) -> Source:
        parse_source(CONFIG, name, section)  # ConfigError for an invalid section
        return self.made.setdefault(name, FakeSource(name, **self.kwargs))  # type: ignore[return-value]


def change(db: Path, **settings: Any) -> None:
    with WatchStore(db) as store:
        store.set_settings("mydealz", settings)


def test_a_changed_section_reaches_the_session_between_cycles_never_inside_one(
    tg: FakeTelegram, db: Path
):
    release = threading.Event()
    src = FakeSource("mydealz", on_poll=lambda s: release.wait(10))
    try:
        with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
            wait_until(lambda: src.in_poll)
            change(db, interval=600)
            run.orchestrator.changed("mydealz", Reseed("tech"))
            time.sleep(0.1)
            assert src.applied == []  # the cycle is still running
            release.set()
            wait_until(lambda: bool(src.applied))
        [(section, changes)] = src.applied
        assert section["interval"] == 600 and len(section["watches"]) == 2
        assert changes == [Reseed("tech")]
        assert not src.applied_during_poll
    finally:
        release.set()


def test_changes_are_delivered_once_in_order(tg: FakeTelegram, db: Path):
    src = FakeSource("mydealz")
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        wait_until(lambda: src.polls >= 1)
        run.orchestrator.changed("mydealz", Reseed("tech"), PostCurrent("tv"))
        wait_until(lambda: bool(src.applied))
        run.orchestrator.changed("mydealz")
        wait_until(lambda: len(src.applied) == 2)
    assert [c for _, c in src.applied] == [[Reseed("tech"), PostCurrent("tv")], []]


def test_an_invalid_reload_is_reported_and_the_source_keeps_running(tg: FakeTelegram, db: Path):
    src = FakeSource("mydealz")
    src.apply_error = ConfigError("interval: too small")
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        wait_until(lambda: src.polls >= 1)
        run.orchestrator.changed("mydealz")
        wait_until(lambda: any("interval: too small" in t for t in texts(tg)))
        polls = src.polls
        wait_until(lambda: src.polls > polls + 3)  # still polling
    assert src.opens == 1


def test_a_failing_reload_restarts_the_source_which_gets_the_changes_again(
    tg: FakeTelegram, db: Path
):
    src = FakeSource("mydealz")
    src.apply_error = RuntimeError("disk full")
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        wait_until(lambda: src.polls >= 1)
        run.orchestrator.changed("mydealz", Reseed("tech"))
        wait_until(lambda: src.opens >= 2)
        src.apply_error = None
        wait_until(lambda: bool(src.applied))
    assert src.applied[0][1] == [Reseed("tech")]


def test_switching_off_lets_the_running_cycle_finish_then_stops_the_thread(
    tg: FakeTelegram, db: Path
):
    release = threading.Event()
    src = FakeSource("mydealz", on_poll=lambda s: release.wait(10))
    try:
        with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
            wait_until(lambda: src.in_poll)
            with WatchStore(db) as store:
                store.set_enabled("mydealz", False)
            run.orchestrator.changed("mydealz")
            time.sleep(0.1)
            assert src.in_poll and run.orchestrator.is_running("mydealz")  # cycle not cut short
            release.set()
            wait_until(lambda: not run.orchestrator.is_running("mydealz"))
            assert src.polls == 1 and src.closed and src.closed_sessions == 1
    finally:
        release.set()


def test_an_idle_source_stops_at_once_when_switched_off(tg: FakeTelegram, db: Path):
    src = FakeSource("mydealz", interval=3600)  # idle for an hour after its first poll
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        wait_until(lambda: src.polls == 1)
        with WatchStore(db) as store:
            store.set_enabled("mydealz", False)
        run.orchestrator.changed("mydealz")
        wait_until(lambda: not run.orchestrator.is_running("mydealz"))


def test_switching_on_starts_the_source_and_runs_its_prepare(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.set_enabled("mydealz", False)
    sources = Sources()
    with Running([], tg, db, source_builder=sources) as run:  # zero Sources at startup
        run.orchestrator.ready.wait(10)
        assert not run.orchestrator.is_running("mydealz")
        with WatchStore(db) as store:
            store.set_enabled("mydealz", True)
        run.orchestrator.changed("mydealz")
        wait_until(lambda: "mydealz" in sources.made and sources.made["mydealz"].polls >= 2)
        assert sources.made["mydealz"].prepared
        assert run.orchestrator.is_running("mydealz")
    assert sources.made["mydealz"].closed


def test_switching_off_and_on_again_starts_a_fresh_source(tg: FakeTelegram, db: Path):
    first = FakeSource("mydealz")
    sources = Sources()
    with Running([first], tg, db, source_builder=sources) as run:  # type: ignore[list-item]
        wait_until(lambda: first.polls >= 2)
        with WatchStore(db) as store:
            store.set_enabled("mydealz", False)
        run.orchestrator.changed("mydealz")
        wait_until(lambda: not run.orchestrator.is_running("mydealz"))
        with WatchStore(db) as store:
            store.set_enabled("mydealz", True)
        run.orchestrator.changed("mydealz")
        wait_until(lambda: "mydealz" in sources.made and sources.made["mydealz"].polls >= 2)
    assert sources.made["mydealz"] is not first and first.closed


def test_a_source_that_cannot_start_is_switched_off_again_and_reported(
    tg: FakeTelegram, db: Path
):
    with WatchStore(db) as store:
        store.set_enabled("mydealz", False)
    sources = Sources(prepare_error=ConfigError("location 'Nirgendwo' not found"))
    with Running([], tg, db, source_builder=sources) as run:
        run.orchestrator.ready.wait(10)
        with WatchStore(db) as store:
            store.set_enabled("mydealz", True)
        run.orchestrator.changed("mydealz")
        wait_until(lambda: any("Nirgendwo" in t for t in texts(tg)))
        wait_until(lambda: not run.orchestrator.is_running("mydealz"))
    with WatchStore(db) as store:
        assert not store.is_enabled("mydealz")
    assert sources.made["mydealz"].closed


def test_switching_on_checks_the_chats_of_the_source_first(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.set_enabled("mydealz", False)
    tg.chat_errors[777] = (400, "Bad Request: chat not found")
    sources = Sources(uses=[ChatUse(777, "watch 'tech'", True)])
    with Running([], tg, db, source_builder=sources) as run:
        run.orchestrator.ready.wait(10)
        with WatchStore(db) as store:
            store.set_enabled("mydealz", True)
        run.orchestrator.changed("mydealz")
        wait_until(lambda: any("777" in t for t in texts(tg)))
        wait_until(lambda: not run.orchestrator.is_running("mydealz"))
    assert not sources.made["mydealz"].prepared  # the check failed before prepare


def test_a_source_without_watches_does_not_run_and_starts_with_the_first_one(
    tg: FakeTelegram, tmp_path: Path
):
    db = tmp_path / "s.db"
    with WatchStore(db) as store:
        store.set_enabled("mydealz", True)  # on, but empty
    sources = Sources()
    with Running([], tg, db, source_builder=sources) as run:
        run.orchestrator.ready.wait(10)
        run.orchestrator.changed("mydealz")
        assert not run.orchestrator.is_running("mydealz")
        with WatchStore(db) as store:
            store.upsert_watch("mydealz", {"name": "tv"})
        run.orchestrator.changed("mydealz")
        wait_until(lambda: "mydealz" in sources.made and sources.made["mydealz"].polls >= 1)
        with WatchStore(db) as store:
            store.remove_watch("mydealz", "tv")
        run.orchestrator.changed("mydealz")
        wait_until(lambda: not run.orchestrator.is_running("mydealz"))


# ---- Admin chat ------------------------------------------------------------------------------
def test_list_has_a_switch_button_per_source(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=Sources()):
        tg.message(ADMIN, "/list")
        wait_until(lambda: bool(by_method(tg, "sendMessage")))
    assert ("Switch off mydealz", encode_callback("source", "mydealz", "off")) in buttons(
        by_method(tg, "sendMessage")[0])


def test_the_switch_button_turns_a_source_off_and_on(tg: FakeTelegram, db: Path):
    src = FakeSource("mydealz")
    sources = Sources()
    sources.made["mydealz"] = src
    with Running([src], tg, db, source_builder=sources) as run:  # type: ignore[list-item]
        wait_until(lambda: src.polls >= 1)
        tg.press(ADMIN, encode_callback("source", "mydealz", "off"), query_id="q1")
        wait_until(lambda: not run.orchestrator.is_running("mydealz"))
        assert not WatchStore(db).is_enabled("mydealz")
        wait_until(lambda: any("switched off" in e.text for e in by_method(tg, "editMessageText")))
        assert by_method(tg, "answerCallbackQuery")
        tg.press(ADMIN, encode_callback("source", "mydealz", "on"), query_id="q2")
        wait_until(lambda: run.orchestrator.is_running("mydealz"))
        assert WatchStore(db).is_enabled("mydealz")


def test_settings_shows_the_current_settings_as_yaml(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=Sources()):
        tg.message(ADMIN, "/settings mydealz")
        wait_until(lambda: bool(texts(tg)))
    text = texts(tg)[0]
    assert "<pre>" in text and "interval: 90" in text


def test_settings_with_a_yaml_block_saves_and_applies_it_to_the_running_source(
    tg: FakeTelegram, db: Path
):
    src = FakeSource("mydealz")
    sources = Sources()
    sources.made["mydealz"] = src
    with Running([src], tg, db, source_builder=sources):  # type: ignore[list-item]
        tg.message(ADMIN, "/settings mydealz\ninterval: 600\nrecheck_interval: 7200")
        wait_until(lambda: bool(src.applied))
    with WatchStore(db) as store:
        section = store.all_sections()["mydealz"]
    assert section["interval"] == 600 and section["recheck_interval"] == 7200
    assert len(section["watches"]) == 2  # the Watches are untouched
    assert "next cycle" in texts(tg)[-1]


@pytest.mark.parametrize("message", [
    "/settings mydealz\ninterval: 1",                 # below the minimum
    "/settings mydealz\ninterval: [1, 2",             # not YAML
    "/settings mydealz\n- a\n- b",                    # not a mapping
    "/settings mydealz\nbogus: 1",                    # unknown key
    "/settings mydealz\nwatches: []",                 # not a setting
    "/settings kleinanzeigen\ninterval: 20",          # below the minimum
    "/settings kleinanzeigen\nhearted_interval: 20",  # below the minimum
])
def test_invalid_settings_change_nothing(tg: FakeTelegram, db: Path, message: str):
    with WatchStore(db) as store:
        before = store.all_sections()
    with Running([], tg, db, source_builder=Sources()):
        tg.message(ADMIN, message)
        wait_until(lambda: bool(texts(tg)))
    assert texts(tg)[0].startswith("Not changed")
    with WatchStore(db) as store:
        assert store.all_sections() == before


def test_settings_sets_and_clears_the_hearted_interval(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=Sources()):
        tg.message(ADMIN, "/settings kleinanzeigen\ninterval: 600\nhearted_interval: 120")
        wait_until(lambda: len(texts(tg)) == 1)
        with WatchStore(db) as store:
            assert store.all_sections()["kleinanzeigen"]["hearted_interval"] == 120
        tg.message(ADMIN, "/settings kleinanzeigen\ninterval: 600")  # left out: cleared
        wait_until(lambda: len(texts(tg)) == 2)
    with WatchStore(db) as store:
        assert "hearted_interval" not in store.all_sections()["kleinanzeigen"]


def test_settings_without_a_known_source_explains_itself(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=Sources()):
        tg.message(ADMIN, "/settings nowhere")
        wait_until(lambda: bool(texts(tg)))
    assert "Usage" in texts(tg)[0]


def test_settings_yaml_round_trips(tg: FakeTelegram, db: Path):
    """What /settings shows can be sent back unchanged."""
    with Running([], tg, db, source_builder=Sources()):
        tg.message(ADMIN, "/settings mydealz")
        wait_until(lambda: bool(texts(tg)))
        shown = texts(tg)[0].split("<pre>")[1].split("</pre>")[0]
        tg.message(ADMIN, "/settings mydealz\n" + shown)
        wait_until(lambda: len(texts(tg)) == 2)
    assert yaml.safe_load(shown) == {"interval": 90}
    assert "saved" in texts(tg)[1]


# ---- the real Sources ------------------------------------------------------------------------
def test_the_real_mydealz_source_uses_a_changed_interval_for_its_next_poll(
    tg: FakeTelegram, db: Path
):
    site = FakeMydealz()
    first = parse_source(CONFIG, "mydealz", {"watches": MD["watches"]})
    source = MydealzSource(first, transport=site.transport,
                           parse=lambda sec: parse_source(CONFIG, "mydealz", sec))  # type: ignore[arg-type]
    with Running([source], tg, db) as run:  # type: ignore[list-item]
        wait_until(lambda: len(site.requests) >= 1)
        change(db, interval=3600, recheck_interval=7200)
        run.orchestrator.changed("mydealz")
        wait_until(lambda: source._config.interval == 3600)  # noqa: SLF001
    assert source._config.recheck_interval == 7200  # noqa: SLF001
    assert len(source._config.watches) == 2  # noqa: SLF001


def test_the_real_kleinanzeigen_source_reloads_its_searches_and_idles_without_any(tmp_path: Path):
    parse = lambda sec: parse_source(CONFIG, "kleinanzeigen", sec)  # noqa: E731
    source = KleinanzeigenSource(parse(KA), parse=parse,  # type: ignore[arg-type]
                                 transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    db = tmp_path / "ka.db"
    source.prepare(db, lambda s: None)
    session = source.open(SourceContext(db, None, lambda: 0.0, lambda s: None, lambda: False))  # type: ignore[arg-type]
    try:
        assert session.due_at() == 0.0
        session.apply_changes({"searches": []}, [])
        assert session.due_at() == 0.0  # no search to poll, but the Hearted pass is due
        session.apply_changes({"searches": [{"name": "neu", "term": "bike"}]}, [])
        assert session.due_at() == 0.0 and source._config.searches[0].name == "neu"  # noqa: SLF001
        with pytest.raises(ConfigError):
            session.apply_changes({"searches": [{"name": "kaputt"}]}, [])
        assert source._config.searches[0].name == "neu"  # the old one stays  # noqa: SLF001
    finally:
        session.close()
        source.close()


# ---- a change stops the cycle that is running -------------------------------------------
def long_first_poll(src_reasons: list[str], started: threading.Event):
    """An `on_poll` whose first cycle runs until its checkpoint says stop (like a backfill)."""
    def on_poll(session: FakeSession) -> None:
        if session.source.polls != 1:
            return
        started.set()
        deadline = time.monotonic() + 10
        while not session.ctx.should_stop() and time.monotonic() < deadline:
            time.sleep(0.002)
        src_reasons.append(session.ctx.stop_reason())
    return on_poll


def test_a_change_cuts_the_running_cycle_short_and_is_applied_before_the_next(
    tg: FakeTelegram, db: Path
):
    reasons: list[str] = []
    started = threading.Event()
    src = FakeSource("mydealz", on_poll=long_first_poll(reasons, started))
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        wait_until(started.is_set)
        change(db, interval=600)
        run.orchestrator.changed("mydealz", PostCurrent("tv"))
        wait_until(lambda: bool(src.applied) and src.polls >= 2)
    assert reasons == ["settings changed"]
    [(section, changes)] = src.applied
    assert section["interval"] == 600 and changes == [PostCurrent("tv")]
    assert not src.applied_during_poll  # the cycle had returned when the change was applied


def test_shutdown_still_says_it_is_shutting_down(tg: FakeTelegram, db: Path):
    reasons: list[str] = []
    started = threading.Event()
    src = FakeSource("mydealz", on_poll=long_first_poll(reasons, started))
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        wait_until(started.is_set)
        run.stop.set()
    assert reasons == ["shutting down"]


def test_pausing_a_watch_cuts_the_cycle_and_reloads_without_it(tg: FakeTelegram, db: Path):
    reasons: list[str] = []
    started = threading.Event()
    src = FakeSource("mydealz", on_poll=long_first_poll(reasons, started))
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        wait_until(started.is_set)
        with WatchStore(db) as store:
            store.set_paused("mydealz", "tv", True)
        run.orchestrator.changed("mydealz")
        wait_until(lambda: bool(src.applied))
    assert reasons == ["settings changed"]
    [(section, _)] = src.applied
    assert "tv" not in [w["name"] for w in section["watches"]]


def test_pausing_the_last_watch_stops_the_cycle_and_the_source(tg: FakeTelegram, db: Path):
    reasons: list[str] = []
    started = threading.Event()
    src = FakeSource("mydealz", on_poll=long_first_poll(reasons, started))
    with Running([src], tg, db, source_builder=Sources()) as run:  # type: ignore[list-item]
        wait_until(started.is_set)
        with WatchStore(db) as store:
            for w in store.all_sections()["mydealz"]["watches"]:
                store.set_paused("mydealz", w["name"], True)
        run.orchestrator.changed("mydealz")
        wait_until(lambda: not run.orchestrator.is_running("mydealz"))
    assert reasons == ["settings changed"] and src.polls == 1


def test_the_real_kleinanzeigen_source_does_not_spin_with_no_search_and_nothing_followed(tmp_path: Path):
    parse = lambda sec: parse_source(CONFIG, "kleinanzeigen", sec)  # noqa: E731
    source = KleinanzeigenSource(parse(KA), parse=parse,  # type: ignore[arg-type]
                                 transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    db = tmp_path / "ka.db"
    source.prepare(db, lambda s: None)
    session = source.open(SourceContext(db, None, lambda: 0.0, lambda s: None, lambda: False))  # type: ignore[arg-type]
    try:
        session.apply_changes({"searches": []}, [])
        assert session.due_at() == 0.0
        session.poll()  # the Hearted pass finds nothing followed and schedules the next one
        assert session.due_at() > 0.0
    finally:
        session.close()
