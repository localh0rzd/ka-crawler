"""Kleinanzeigen behaviour under `watcher`: the long-running loop and the command line."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import pytest

from ka_crawler.config import Config
from ka_crawler.store import Store
from watcher.cli import main
from watcher.kleinanzeigen import KleinanzeigenSource
from watcher.orchestrator import Orchestrator

from .conftest import (
    ADMIN, TOKEN, FakeClock, World, item, make_config, make_search, seed_watch,
)


def run_watcher(
    config: Config, db: Path, w: World, clock: FakeClock, *, seconds: float
) -> None:
    """Run the Orchestrator with the Kleinanzeigen Source on the fake clock for `seconds`."""
    stop = threading.Event()
    start = clock()

    def sleep(s: float) -> None:  # only the Source thread sleeps, so the clock has one writer
        clock.sleep(s)
        if clock() - start > seconds:
            stop.set()

    Orchestrator(
        [KleinanzeigenSource(config, transport=w.client._transport)], token=TOKEN,
        admin_chat_id=ADMIN, db_path=db, http=w.client, stop=stop, clock=clock, sleep=sleep, listen_poll=0,
    ).run()


def test_polls_repeatedly_at_jittered_intervals(
    store: Store, db_path: Path, clock: FakeClock, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO)
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos")
    store.mark_seeded("rad")
    polls = lambda: sum(  # noqa: E731
        not r.url.path.startswith("/s-anzeige/") for r in w.ka_requests
    )
    run_watcher(make_config(make_search()), db_path, w, clock, seconds=3000)
    assert 7 <= polls() <= 15  # ~every 5 minutes for ~50 minutes
    assert "search=rad seen=1" in caplog.text


def test_once_prints_matches_without_telegram(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    from .conftest import listing_html, with_description

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos", with_description(listing_html("no_photos"), "unbenutzt"))
    db = seed_watch(tmp_path / "x.db")
    before = db.read_bytes()
    rc = main(["--once", "--db", str(db)], transport=w.client._transport)
    assert rc == 0
    assert "Nachhilfe für Schule" in capsys.readouterr().out
    assert w.tg_calls == 0
    assert db.read_bytes() == before  # a dry run writes no state


def test_startup_errors_exit_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    rc = main(["--db", str(seed_watch(tmp_path / "x.db"))], transport=World().client._transport)
    assert rc == 2
    assert "TELEGRAM_BOT_TOKEN" in capsys.readouterr().err


def test_unknown_city_fails_startup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setattr("time.sleep", lambda s: None)
    w = World()
    w.location_json = '{"_0": "Deutschland"}'
    rc = main(["--db", str(seed_watch(tmp_path / "x.db"))],
              transport=w.client._transport)
    assert rc == 2
    assert "Leipzig" in capsys.readouterr().err


def test_unreachable_target_chat_is_a_clear_startup_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setattr("time.sleep", lambda s: None)
    w = World()
    w.chat_errors[1] = (403, "Forbidden: bot is not a member of the channel chat")
    rc = main(["--db", str(seed_watch(tmp_path / "x.db"))],
              transport=w.client._transport)
    assert rc == 2
    err = capsys.readouterr().err
    assert "startup error" in err and "chat 1" in err and "Is the bot a member" in err
    assert w.sent == []


def test_blocked_location_lookup_is_a_clear_startup_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setattr("time.sleep", lambda s: None)
    w = World()
    w.location_status = 429
    rc = main(["--db", str(seed_watch(tmp_path / "x.db"))],
              transport=w.client._transport)
    err = capsys.readouterr().err
    assert rc == 2
    assert "'x'" in err and "Leipzig" in err and "blocked" in err
    assert "Traceback" not in err


def test_politeness_delay_is_shared_between_location_lookup_and_first_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from .conftest import listing_html

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    sleeps: list[float] = []
    monkeypatch.setattr("time.sleep", sleeps.append)
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos", listing_html("no_photos"))
    assert main(["--once", "--db", str(seed_watch(tmp_path / "x.db"))],
                transport=w.client._transport) == 0
    assert len(w.ka_requests) == 3  # location lookup, search page, listing
    assert len(sleeps) == 2  # a pause before the search page as well


def test_sigterm_stops_gracefully_without_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import os
    import signal
    import threading

    from .conftest import fixture_text

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    w = World()
    w.search_override = fixture_text("search_empty.html")
    previous = signal.getsignal(signal.SIGTERM)
    timer = threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGTERM))
    timer.start()
    try:
        rc = main(["--db", str(seed_watch(tmp_path / "x.db"))],
                  transport=w.client._transport)
    finally:
        timer.cancel()
        signal.signal(signal.SIGTERM, previous)
    assert rc == 0


def test_bot_token_never_appears_in_info_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    from .conftest import listing_html, with_description

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr("ka_crawler.client.DELAY_RANGE", (0.0, 0.0))
    caplog.set_level(logging.INFO)
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos", with_description(listing_html("no_photos"), "unbenutzt"))
    db = tmp_path / "x.db"
    seed = Store(db)
    seed.mark_seeded("x")
    seed.close()
    # one real cycle through the CLI (sends to Telegram), then stop via SIGTERM
    import os
    import signal
    import threading

    previous = signal.getsignal(signal.SIGTERM)
    timer = threading.Timer(1.0, os.kill, (os.getpid(), signal.SIGTERM))
    timer.start()
    try:
        rc = main(["--db", str(seed_watch(db))],
                  transport=w.client._transport)
    finally:
        timer.cancel()
        signal.signal(signal.SIGTERM, previous)
    assert rc == 0
    assert [r.method for r in w.sent] == ["sendMessage"]  # Telegram really was called
    assert "TESTTOKEN" not in caplog.text and TOKEN not in caplog.text
    assert "api.telegram.org" not in caplog.text


# ---- channels with comments, under the Orchestrator -----------------------------------------
def test_getchat_failure_stops_the_watcher_before_any_cycle(
    db_path: Path, clock: FakeClock
):
    from tgpost import TelegramConfigError

    from .test_cycle import CHANNEL, channel_cfg, channel_world

    w = channel_world()
    w.chat_errors[CHANNEL] = (400, "Bad Request: chat not found")
    with pytest.raises(TelegramConfigError, match=str(CHANNEL)):
        run_watcher(channel_cfg(), db_path, w, clock, seconds=100)
    assert w.ka_requests == [] and w.sent == []


def test_watcher_discovers_channels_and_posts_comments(
    store: Store, db_path: Path, clock: FakeClock
):
    from .test_cycle import GROUP, channel_cfg, channel_world, seeded

    w = channel_world()
    w.clock = clock
    seeded(store)
    run_watcher(channel_cfg(), db_path, w, clock, seconds=100)
    sent = [r for r in w.sent if r.method != "setMyCommands"]
    # the forward of the buttons is deleted from the discussion group by the listener thread,
    # whenever it reads it: once, but not at a fixed place among the Source's own messages
    assert [r.method for r in sent].count("deleteMessage") == 1
    posts = [r for r in sent if r.method != "deleteMessage"]
    # the buttons (the one message that notifies), the channel post (silent), the description
    # comment
    assert [r.method for r in posts] == ["sendMessage", "sendMediaGroup", "sendMessage"]
    assert posts[0].json is not None and "disable_notification" not in posts[0].json
    assert posts[0].json["reply_markup"]
    assert posts[1].fields["disable_notification"] == "true"
    assert posts[2].chat_id == GROUP
