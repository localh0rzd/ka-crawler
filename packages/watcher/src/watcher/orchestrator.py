"""The Orchestrator: startup, one thread per Source, one bot."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

import httpx
from tgpost import WARNING_INTERVAL, PostStore, TelegramError, check_telegram

from .adminchat import Dispatcher
from .commands import build_dispatcher
from .hub import TelegramHub
from .listener import AdminListener
from .source import Source, SourceContext, SourceSession

log = logging.getLogger(__name__)

RESTART_PAUSE = 60.0  # between a crashed Source thread and its restart
LISTEN_POLL = 2  # seconds one listener getUpdates waits; the hub lock is held meanwhile
LISTEN_GAP = 0.1  # pause between two listener polls, so a waiting Source can take the lock
ERROR_PAUSE = 5.0  # after a failed listener poll


class Orchestrator:
    """Runs every Source in its own thread on its own schedule and owns the one bot.

    The listener's pauses are real time (`stop.wait`), never the injectable `sleep`, which tests
    use as a fake clock. `sleep` must return early when `stop` is set (e.g. `stop.wait`). `clock`, `sleep` and
    `restart_pause` are injectable for tests. `start_warning` is sent to the Admin chat once at
    startup. `before_prepare` runs once after the Telegram
    check and before the state file is first opened (the one-time import of the YAML Watches).
    """

    def __init__(
        self,
        sources: Sequence[Source],
        *,
        token: str,
        admin_chat_id: int | str | None,
        db_path: Path,
        http: httpx.Client,
        stop: threading.Event,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] | None = None,
        restart_pause: float = RESTART_PAUSE,
        before_prepare: Callable[[], None] | None = None,
        start_warning: str | None = None,
        listen_poll: int = LISTEN_POLL,
        listen_gap: float = LISTEN_GAP,
        error_pause: float = ERROR_PAUSE,
    ) -> None:
        self._sources = list(sources)
        self._token = token
        self._admin = admin_chat_id
        self._db_path = db_path
        self._http = http
        self._stop = stop
        self._clock = clock
        self._sleep: Callable[[float], None] = sleep if sleep is not None else self._wait
        self._restart_pause = restart_pause
        self._before_prepare = before_prepare
        self._start_warning = start_warning
        self._listen_poll, self._listen_gap, self._error_pause = listen_poll, listen_gap, error_pause
        self._last_report: dict[str, float] = {}
        self._hub: TelegramHub | None = None
        self._dispatcher: Dispatcher = build_dispatcher()

    def _wait(self, seconds: float) -> None:
        self._stop.wait(seconds)

    def run(self) -> None:
        """Start up, run until `stop` is set, shut down. Startup errors (ConfigError,
        TelegramError) are raised before any thread runs."""
        chats = [use for s in self._sources for use in s.chat_uses()]
        check_telegram(self._token, chats, self._http, self._sleep)
        if self._before_prepare is not None:
            self._before_prepare()
        db: sqlite3.Connection | None = None
        try:
            for source in self._sources:
                source.prepare(self._db_path, self._sleep)  # may migrate the state file
            # the Poster's connection is used by whichever thread holds the hub's lock
            db = sqlite3.connect(str(self._db_path), timeout=30.0, check_same_thread=False)
            db.execute("PRAGMA journal_mode=WAL")
            hub = TelegramHub(
                self._http, self._token, self._sleep, self._clock, PostStore(db),
                [s.name for s in self._sources],
            )
            hub.discover(u.chat_id for u in chats if u.target)
            self._hub = hub
            self._send_start_warning(hub)
            listener = AdminListener(
                hub, self._db_path, self._admin, self._dispatcher, self._stop, self._wait,
                poll_timeout=self._listen_poll, gap=self._listen_gap,
                error_pause=self._error_pause,
            )
            threads = [threading.Thread(target=listener.run, name="admin-listener")] + [
                threading.Thread(target=self._run_source, args=(s,), name=f"source-{s.name}")
                for s in self._sources
            ]
            for t in threads:
                t.start()
            try:
                self._stop.wait()
            finally:
                self._stop.set()
                for t in threads:
                    t.join()
        finally:
            for source in self._sources:
                source.close()
            if db is not None:
                db.close()

    def _send_start_warning(self, hub: TelegramHub) -> None:
        if self._start_warning is None:
            return
        if self._admin is None:
            log.warning("no admin chat configured; not reported: %s", self._start_warning)
            return
        try:
            hub.send_warning(self._admin, self._start_warning)
        except TelegramError as exc:
            log.error("could not send the startup warning: %s", exc)

    # ---- one Source thread -------------------------------------------------------------------
    def _run_source(self, source: Source) -> None:
        while not self._stop.is_set():
            try:
                self._serve(source)
            except Exception as exc:  # noqa: BLE001 - one Source must never take the process down
                log.exception("source %s crashed; restarting in %.0fs", source.name,
                              self._restart_pause)
                self._report_crash(source, exc)
                self._sleep(self._restart_pause)

    def _serve(self, source: Source) -> None:
        hub = self._hub
        assert hub is not None
        ctx = SourceContext(
            self._db_path, hub.view(source.name), self._clock, self._sleep, self._stop.is_set
        )
        session = source.open(ctx)
        try:
            hub.set_download(source.name, session.download)
            while not self._stop.is_set():
                wait = session.due_at() - self._clock()
                if wait > 0:
                    self._sleep(wait)
                    continue
                self._hand_over_hearts(hub, source, session)
                session.poll()
                session.recheck()
        finally:
            try:
                session.close()
            except Exception:  # noqa: BLE001 - must not mask the error that ended the session
                log.exception("closing the %s session failed", source.name)

    def _hand_over_hearts(self, hub: TelegramHub, source: Source, session: SourceSession) -> None:
        """Give this Source the hearts the listener queued for it since its last cycle."""
        hearts = hub.take_hearts(source.name)
        if not hearts:
            return
        try:
            session.apply_hearts(hearts)
        except BaseException:
            hub.requeue_hearts(source.name, hearts)
            raise

    def _report_crash(self, source: Source, exc: Exception) -> None:
        now = self._clock()
        last = self._last_report.get(source.name)
        if last is not None and now - last < WARNING_INTERVAL:
            return
        text = (f"{source.name}: stopped with {type(exc).__name__}: {exc}. "
                f"Restarting in {self._restart_pause:.0f} s.")
        if self._admin is None or self._hub is None:
            self._last_report[source.name] = now
            log.warning("no admin chat configured; crash not reported: %s", text)
            return
        try:
            self._hub.send_warning(self._admin, text)
        except TelegramError as exc2:
            log.error("could not report the crash of %s: %s", source.name, exc2)
            return
        self._last_report[source.name] = now

