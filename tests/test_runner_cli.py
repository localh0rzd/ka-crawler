from __future__ import annotations

import logging
from pathlib import Path

import httpx
import pytest

from ka_crawler.cli import main
from ka_crawler.runner import IDLE_TICK, run_forever
from ka_crawler.store import Store

from .conftest import FakeClock, World, item, make_config, make_search


def test_run_forever_polls_repeatedly_at_jittered_intervals(
    store: Store, clock: FakeClock, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO)
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos")
    store.mark_seeded("rad")
    polls = lambda: sum(  # noqa: E731
        not r.url.path.startswith("/s-anzeige/") for r in w.ka_requests
    )
    start = clock()
    run_forever(make_config(make_search()), store, w.client, clock=clock, sleep=clock.sleep,
                should_stop=lambda: clock() - start > 3000)
    assert 7 <= polls() <= 15  # ~every 5 minutes for ~50 minutes
    assert "search=rad seen=1" in caplog.text


def test_run_forever_survives_crashes(store: Store, clock: FakeClock, monkeypatch: pytest.MonkeyPatch):
    import ka_crawler.runner as runner

    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise RuntimeError("kaboom")

    monkeypatch.setattr(runner, "run_cycle", boom)
    stops = iter([False, False, False, True])
    run_forever(make_config(make_search()), store, World().client, clock=clock,
                sleep=clock.sleep, should_stop=lambda: next(stops))
    assert len(calls) == 3
    assert clock.sleeps == [IDLE_TICK] * 3


def write_config(tmp_path: Path) -> Path:
    p = tmp_path / "c.yaml"
    p.write_text(
        "telegram: {default_chat_id: 1}\nsearches:\n  - name: x\n    term: rennrad\n"
        "    location: Leipzig\n    radius_km: 10\n    match: {all: [unbenutzt]}\n"
    )
    return p


def test_once_prints_matches_without_telegram(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    from .conftest import with_description, listing_html

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos", with_description(listing_html("no_photos"), "unbenutzt"))
    rc = main(["--once", "-c", str(write_config(tmp_path)), "--db", str(tmp_path / "x.db")],
              transport=w.client._transport)
    assert rc == 0
    assert "Nachhilfe für Schule" in capsys.readouterr().out
    assert w.tg_calls == 0
    assert not (tmp_path / "x.db").exists()


def test_startup_errors_exit_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    rc = main(["-c", str(write_config(tmp_path))], transport=World().client._transport)
    assert rc == 2
    assert "TELEGRAM_BOT_TOKEN" in capsys.readouterr().err


def test_unknown_city_fails_startup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setattr("time.sleep", lambda s: None)
    w = World()
    w.location_json = '{"_0": "Deutschland"}'
    rc = main(["-c", str(write_config(tmp_path)), "--db", str(tmp_path / "x.db")],
              transport=w.client._transport)
    assert rc == 2
    assert "Leipzig" in capsys.readouterr().err


def test_unreachable_target_chat_is_a_clear_startup_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:TESTTOKEN")
    monkeypatch.setattr("time.sleep", lambda s: None)
    w = World()
    w.chat_errors[1] = (403, "Forbidden: bot is not a member of the channel chat")
    rc = main(["-c", str(write_config(tmp_path)), "--db", str(tmp_path / "x.db")],
              transport=w.client._transport)
    assert rc == 2
    err = capsys.readouterr().err
    assert "startup error" in err and "chat 1" in err and "Is the bot a member" in err
    assert w.sent == []


def test_blocked_location_lookup_is_a_clear_startup_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setattr("time.sleep", lambda s: None)
    w = World()
    w.location_status = 429
    rc = main(["-c", str(write_config(tmp_path)), "--db", str(tmp_path / "x.db")],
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
    assert main(["--once", "-c", str(write_config(tmp_path))],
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

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:TESTTOKEN")
    w = World()
    w.search_override = fixture_text("search_empty.html")
    previous = signal.getsignal(signal.SIGTERM)
    timer = threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGTERM))
    timer.start()
    try:
        rc = main(["-c", str(write_config(tmp_path)), "--db", str(tmp_path / "x.db")],
                  transport=w.client._transport)
    finally:
        timer.cancel()
        signal.signal(signal.SIGTERM, previous)
    assert rc == 0


def test_bot_token_never_appears_in_info_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    from .conftest import TOKEN, listing_html, with_description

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
        rc = main(["-c", str(write_config(tmp_path)), "--db", str(db)],
                  transport=w.client._transport)
    finally:
        timer.cancel()
        signal.signal(signal.SIGTERM, previous)
    assert rc == 0
    assert [r.method for r in w.sent] == ["sendMessage"]  # Telegram really was called
    assert "TESTTOKEN" not in caplog.text and TOKEN not in caplog.text
    assert "api.telegram.org" not in caplog.text


def test_redact_removes_token_from_urls_and_tracebacks():
    from ka_crawler.logsetup import RedactingFormatter, redact

    assert redact("POST https://api.telegram.org/bot123:AB-c_d/sendMessage x") == (
        "POST https://api.telegram.org/bot<redacted>/sendMessage x"
    )
    try:
        raise RuntimeError("boom https://api.telegram.org/bot123:SECRET/getMe")
    except RuntimeError:
        import sys

        rec = logging.LogRecord("n", logging.ERROR, "f", 1, "failed", None, sys.exc_info())
    assert "SECRET" not in RedactingFormatter("%(message)s").format(rec)
