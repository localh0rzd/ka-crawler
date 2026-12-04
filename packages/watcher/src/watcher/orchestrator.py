"""The Orchestrator: startup, one thread per Source, one bot."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
from tgpost import (
    WARNING_INTERVAL,
    ChatLookupError,
    PostStore,
    TelegramConfigError,
    TelegramError,
    check_telegram,
)
from watchconfig import ConfigError

from .adminchat import Dispatcher
from .commands import build_dispatcher
from .hub import TelegramHub
from .listener import AdminListener
from .source import Change, Forget, Rename, Source, SourceBuilder, SourceContext, SourceSession
from .state import StateError, forget_watch_state, rename_watch_state
from .watchstore import WATCH_KEYS, WatchStore

log = logging.getLogger(__name__)

RESTART_PAUSE = 60.0  # between a crashed Source thread and its restart
LISTEN_POLL = 2  # seconds one listener getUpdates waits; the hub lock is held meanwhile
LISTEN_GAP = 0.1  # pause between two listener polls, so a waiting Source can take the lock
ERROR_PAUSE = 5.0  # after a failed listener poll
MAX_IDLE = 3600.0  # longest single wait of an idle Source thread


@dataclass(frozen=True)
class _Applied:
    """A `Forget` / `Rename` whose state change is done but not yet handed to the session (a
    crash in between must not run the state change again)."""

    change: Forget | Rename


@dataclass
class _Runner:
    """One Source thread and the flags the Orchestrator uses to steer it."""

    source: Source
    prepared: bool  # False: the thread runs the startup steps (Telegram check, prepare) first
    off: threading.Event = field(default_factory=threading.Event)  # stop after this cycle
    wake: threading.Event = field(default_factory=threading.Event)  # leave the idle wait now
    lock: threading.Lock = field(default_factory=threading.Lock)
    dirty: bool = False  # the section in the store changed; reload before the next cycle
    changes: list[Change | _Applied] = field(default_factory=list)  # handed over with that reload


class Orchestrator:
    """Runs every Source in its own thread on its own schedule and owns the one bot.

    Live changes (`changed`, the `SourceControl` the Admin chat commands use): a Source whose
    store state says it should run is started (its thread runs the Telegram check and `prepare`
    first, then the usual loop); one that should not is stopped after its current cycle; a
    running one reloads its section and gets the `Change`s between two cycles, never inside
    one. `source_builder` makes the Source for a start from the store (without it, only the
    `sources` given here can run, and sections cannot be validated).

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
        source_builder: SourceBuilder | None = None,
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
        self._custom_sleep = sleep is not None
        self._sleep: Callable[[float], None] = sleep if sleep is not None else self._wait
        self._restart_pause = restart_pause
        self._before_prepare = before_prepare
        self._start_warning = start_warning
        self._builder = source_builder
        self._listen_poll, self._listen_gap, self._error_pause = listen_poll, listen_gap, error_pause
        self._last_report: dict[str, float] = {}
        self._hub: TelegramHub | None = None
        self._dispatcher: Dispatcher = build_dispatcher()
        self._runners: dict[str, _Runner] = {}  # the Sources that run now (or are starting)
        self._threads: list[threading.Thread] = []
        self._runners_lock = threading.Lock()  # guards `_runners`, `_threads` and `_closed`
        self._closed: set[int] = set()
        self.ready = threading.Event()  # set once the listener and the Sources are started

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
                [*WATCH_KEYS, *(s.name for s in self._sources)],  # hearts of a Source that is off wait
            )
            hub.discover(u.chat_id for u in chats if u.target)
            self._hub = hub
            self._send_start_warning(hub)
            listener = AdminListener(
                hub, self._db_path, self._admin, self._dispatcher, self._stop, self._wait,
                poll_timeout=self._listen_poll, gap=self._listen_gap,
                error_pause=self._error_pause, control=self,
            )
            listener_thread = threading.Thread(target=listener.run, name="admin-listener")
            listener_thread.start()
            with self._runners_lock:
                for source in self._sources:
                    self._launch(source, prepared=True)
            self.ready.set()
            try:
                self._stop.wait()
            finally:
                self._stop.set()
                listener_thread.join()
                self._join_sources()
        finally:
            for source in self._sources:
                self._close_once(source)
            if db is not None:
                db.close()

    def _join_sources(self) -> None:
        with self._runners_lock:  # no launch after this: `changed` sees `stop` under the lock
            for runner in self._runners.values():
                runner.wake.set()
            threads = list(self._threads)
        for t in threads:
            t.join()

    def _launch(self, source: Source, *, prepared: bool) -> None:
        """Start the thread of `source` (caller holds `_runners_lock`)."""
        runner = _Runner(source, prepared)
        self._runners[source.name] = runner
        thread = threading.Thread(
            target=self._run_source, args=(runner,), name=f"source-{source.name}")
        self._threads.append(thread)
        thread.start()

    def _close_once(self, source: Source) -> None:
        with self._runners_lock:
            if id(source) in self._closed:
                return
            self._closed.add(id(source))
        try:
            source.close()
        except Exception:  # noqa: BLE001 - closing must not hide what ended the run
            log.exception("closing the %s source failed", source.name)

    def _send_start_warning(self, hub: TelegramHub) -> None:
        if self._start_warning is None:
            return
        self._warn_admin(self._start_warning)

    def _warn_admin(self, text: str) -> None:
        if self._admin is None or self._hub is None:
            log.warning("no admin chat configured; not reported: %s", text)
            return
        try:
            self._hub.send_warning(self._admin, text)
        except TelegramError as exc:
            log.error("could not send a warning to the admin chat: %s", exc)

    # ---- live changes (SourceControl) --------------------------------------------------------
    def changed(self, source: str, *changes: Change) -> None:
        problems: list[str] = []
        with self._runners_lock:
            if self._stop.is_set() or self._hub is None:
                return  # shutting down, or still starting up (the start reads the store anyway)
            runner = self._runners.get(source)
            if runner is None:  # nothing runs that could be inside a cycle: do it now
                for change in changes:
                    if isinstance(change, Forget | Rename):
                        self._change_state(source, change, problems)
            with WatchStore(self._db_path) as store:
                section = store.enabled_sections().get(source)
            want = section is not None and bool(section.get(WATCH_KEYS[source]))
            if runner is None:
                if want:
                    self._start_later(source, section or {})
            elif not want:
                with runner.lock:  # the thread stops; what is left is done when it has
                    runner.changes.extend(changes)
                runner.off.set()
                runner.wake.set()
            else:
                runner.off.clear()  # also takes back a stop it has not acted on yet
                with runner.lock:
                    runner.dirty = True
                    runner.changes.extend(changes)
                runner.wake.set()
        for problem in problems:
            self._warn_admin(problem)

    def _change_state(
        self, source: str, change: Forget | Rename, problems: list[str]
    ) -> bool:
        """Remove or rename a Watch in the state file (one transaction). Nothing may run inside
        a cycle of this Source: callers are the Source's own thread between cycles, or have
        checked that it does not run. On failure nothing changed and `problems` gets the text."""
        try:
            if isinstance(change, Forget):
                forget_watch_state(self._db_path, source, change.watch)
            else:
                rename_watch_state(self._db_path, source, change.old, change.new)
        except (StateError, sqlite3.Error) as exc:
            what = (f"removing '{change.watch}'" if isinstance(change, Forget)
                    else f"renaming '{change.old}' to '{change.new}'")
            problems.append(f"{source}: {what} did not work ({exc}). Nothing was changed.")
            return False
        if self._hub is not None:  # hearts waiting for the Source still carry the old name
            if isinstance(change, Forget):
                self._hub.drop_hearts(source, change.watch)
            else:
                self._hub.rename_hearts(source, change.old, change.new)
        return True

    def _start_later(self, name: str, section: Mapping[str, Any]) -> None:
        if self._builder is None:
            log.warning("%s should run now, but no source builder is configured", name)
            return
        try:
            source = self._builder(name, section)
        except ConfigError as exc:
            log.error("cannot start %s: %s", name, exc)
            return
        self._launch(source, prepared=False)

    def is_running(self, source: str) -> bool:
        with self._runners_lock:
            return source in self._runners

    def check_section(self, source: str, section: Mapping[str, Any]) -> None:
        if self._builder is not None:
            self._builder(source, section)  # parsing is all it does: no I/O until prepare()

    def check_watch(self, source: str, section: Mapping[str, Any], name: str) -> list[str]:
        """Parse the Watch, then the network checks, in the calling (listener) thread. The
        Source's own checks go through the running Source (its client, its back-off); the
        chat check talks to Telegram directly and takes the hub lock only for `discover`."""
        if self._builder is None or self._hub is None:
            return []
        built = self._builder(source, section)  # parses: raises ConfigError
        with self._runners_lock:
            runner = self._runners.get(source)
        live = runner.source if runner is not None else None
        try:
            lines = (live or built).check_watch(section, name, self._sleep)
            lines += self._check_chats(built, source)
        finally:
            self._discard(built)
        return lines

    def _check_chats(self, built: Source, source: str) -> list[str]:
        in_use = {str(self._admin)}
        with WatchStore(self._db_path) as store:
            stored = store.all_sections()
        for src, stored_section in stored.items():
            try:
                in_use |= {str(u.chat_id) for u in self._builder_uses(src, stored_section)}
            except ConfigError:
                continue  # already broken in the store; not this Watch's problem
        new = [u for u in built.chat_uses() if u.target and str(u.chat_id) not in in_use]
        if not new:
            return []
        try:
            check_telegram(self._token, new, self._http, self._sleep)
            assert self._hub is not None
            self._hub.discover(u.chat_id for u in new)
        except (TelegramConfigError, ChatLookupError) as exc:
            raise ConfigError(str(exc)) from exc
        return [f"chat {u.chat_id} OK" for u in new]

    def _builder_uses(self, source: str, section: Mapping[str, Any]) -> Sequence[Any]:
        assert self._builder is not None
        built = self._builder(source, section)
        try:
            return built.chat_uses()
        finally:
            self._discard(built)

    def _discard(self, built: Source) -> None:
        """Close a Source that was built only to look at it (never one that runs)."""
        with self._runners_lock:
            running = any(r.source is built for r in self._runners.values())
        if not running and built not in self._sources:
            built.close()

    # ---- one Source thread -------------------------------------------------------------------
    def _run_source(self, runner: _Runner) -> None:
        source = runner.source
        try:
            if not runner.prepared and not self._start_late(runner):
                return
            while True:
                with self._runners_lock:
                    if self._stop.is_set() or runner.off.is_set():
                        self._forget(runner)  # decided under the lock: `changed` cannot miss it
                        return
                try:
                    self._serve(runner)
                except Exception as exc:  # noqa: BLE001 - one Source must never take the process down
                    log.exception("source %s crashed; restarting in %.0fs", source.name,
                                  self._restart_pause)
                    self._report_crash(source, exc)
                    self._idle(runner, self._restart_pause)
        finally:
            with self._runners_lock:
                self._forget(runner)
            self._close_once(source)

    def _forget(self, runner: _Runner) -> None:
        """The thread ends (caller holds `_runners_lock`). Whole-Watch changes that reached it
        too late for its last gap are done now: no cycle can be running."""
        if self._runners.get(runner.source.name) is not runner:
            return
        del self._runners[runner.source.name]
        with runner.lock:
            left, runner.changes = runner.changes, []
        problems: list[str] = []
        for change in left:
            if isinstance(change, Forget | Rename):
                self._change_state(runner.source.name, change, problems)
        for problem in problems:
            self._warn_admin(problem)

    def _start_late(self, runner: _Runner) -> bool:
        """The startup steps for a Source that was switched on: its chats are checked, then it
        is prepared. On failure the Source is switched off again and the Admin chat told."""
        source, hub = runner.source, self._hub
        assert hub is not None
        try:
            uses = source.chat_uses()
            check_telegram(self._token, uses, self._http, self._sleep)
            source.prepare(self._db_path, self._sleep)
            hub.discover(u.chat_id for u in uses if u.target)
        except Exception as exc:  # noqa: BLE001 - whatever it was, the Source stays off
            log.exception("could not start %s", source.name)
            with WatchStore(self._db_path) as store:
                store.set_enabled(source.name, False)
            self._warn_admin(
                f"{source.name}: could not start ({exc}). It is switched off; fix that and "
                "switch it on again.")
            return False
        return True

    def _idle(self, runner: _Runner, seconds: float) -> None:
        """Wait, but not past a stop, a switch-off or a change of this Source. (Tests inject
        a fake-clock `sleep`; it returns at once, so the loop sees the flags anyway.)"""
        if self._custom_sleep:
            self._sleep(seconds)
        else:
            runner.wake.wait(seconds)

    def _serve(self, runner: _Runner) -> None:
        source, hub = runner.source, self._hub
        assert hub is not None
        ctx = SourceContext(
            self._db_path, hub.view(source.name), self._clock, self._sleep, self._stop.is_set
        )
        session = source.open(ctx)
        try:
            hub.set_download(source.name, session.download)
            while True:
                runner.wake.clear()  # before the flags are read: a later set is not lost
                if self._stop.is_set() or runner.off.is_set():
                    return  # between cycles
                self._apply_pending(runner, session)
                wait = session.due_at() - self._clock()
                if wait > 0:
                    self._idle(runner, min(wait, MAX_IDLE))
                    continue
                self._hand_over_hearts(hub, source, session)
                session.poll()
                session.recheck()
        finally:
            try:
                session.close()
            except Exception:  # noqa: BLE001 - must not mask the error that ended the session
                log.exception("closing the %s session failed", source.name)

    def _apply_pending(self, runner: _Runner, session: SourceSession) -> None:
        """Hand a changed section (and the one-shot `Change`s) to the session, between cycles.
        A `Forget` / `Rename` first changes the state file, then reaches the session with the
        section as it is afterwards, so the session never sees a Watch half moved."""
        with runner.lock:
            if not runner.dirty:
                return
            queue, runner.changes, runner.dirty = runner.changes, [], False
        name = runner.source.name
        try:
            while True:
                at = next((i for i, c in enumerate(queue) if isinstance(c, Forget | Rename | _Applied)),
                          None)
                if at is None:
                    self._reload(runner, session, [c for c in queue if not isinstance(c, _Applied)])
                    queue = []
                    return
                if at:  # what came before it is done against the section as it was
                    self._reload(runner, session, [c for c in queue[:at] if not isinstance(c, _Applied)])
                    queue = queue[at:]
                head = queue[0]
                if not isinstance(head, _Applied):
                    assert isinstance(head, Forget | Rename)
                    problems: list[str] = []
                    if not self._change_state(name, head, problems):
                        queue.pop(0)
                        for problem in problems:
                            self._warn_admin(problem)
                        continue
                    queue[0] = head = _Applied(head)
                    self._after_state_change(name, head.change)
                self._reload(runner, session, [head.change])
                queue.pop(0)
        except ConfigError as exc:
            log.warning("%s: changed configuration not applied: %s", name, exc)
            self._warn_admin(f"{name}: the changed configuration was not applied ({exc}). "
                             "It keeps running with the previous one.")
        except BaseException:
            with runner.lock:  # the restarted session gets what is left again
                runner.changes[:0] = queue
                runner.dirty = True
            raise

    def _reload(
        self, runner: _Runner, session: SourceSession, changes: Sequence[Change]
    ) -> None:
        name = runner.source.name
        with WatchStore(self._db_path) as store:
            section = store.enabled_sections().get(name)
        if section is None:
            return  # switched off meanwhile: the loop stops at its next turn
        session.apply_changes(section, changes)
        if not section.get(WATCH_KEYS[name]):
            runner.off.set()  # the last Watch left (removed or paused): nothing to run

    def _after_state_change(self, source: str, change: Forget | Rename) -> None:
        """Tell the Admin chat that a change made between two cycles is done."""
        text = (f"{source}: removed '{change.watch}' and its state." if isinstance(change, Forget)
                else f"{source}: renamed '{change.old}' to '{change.new}'.")
        if self._admin is None or self._hub is None:
            log.info(text)
            return
        try:
            self._hub.send_message(self._admin, text)
        except TelegramError as exc:
            log.error("could not confirm to the admin chat: %s (%s)", text, exc)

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

