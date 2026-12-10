"""The Orchestrator: startup, one thread per Source, one bot."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from dataclasses import dataclass, field, replace
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
from tgpost import (
    WARNING_INTERVAL,
    ChatLookupError,
    ChatUse,
    PostStore,
    TelegramConfigError,
    TelegramError,
    check_telegram,
)
from watchconfig import ConfigError

from .adminchat import Dispatcher
from .chatreport import ChatReporter, make_inspector, make_lookup
from .commands import build_dispatcher
from .hub import TelegramHub
from .listener import AdminListener, register_commands
from .setupcode import SetupCodes
from .source import (
    Backfill, Change, CategoryNode, Forget, Place, Reseed, Rename, Source, SourceBuilder, SourceContext, SourceSession,
)
from .state import StateError, followed_count, pending_dismissals, stopped_copies, forget_watch_state, rename_watch_state, reseed_watch_state
from .sources import SOURCES
from .watchstore import HEARTED_CHAT_KEY, HeartedChat, WatchStore, numeric_chat_id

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
    off: threading.Event = field(default_factory=threading.Event)  # stop at the next checkpoint
    wake: threading.Event = field(default_factory=threading.Event)  # leave the idle wait now
    lock: threading.Lock = field(default_factory=threading.Lock)
    dirty: bool = False  # the section in the store changed; reload before the next cycle
    changes: list[Change | _Applied] = field(default_factory=list)  # handed over with that reload


class Orchestrator:
    """Runs every Source in its own thread on its own schedule and owns the one bot.

    Live changes (`changed`, the `SourceControl` the Admin chat commands use): a Source whose
    store state says it should run is started (its thread runs the Telegram check and `prepare`
    first, then the usual loop); one that should not is stopped; a running one reloads its
    section and gets the `Change`s between two cycles, never inside one. A cycle that is running
    when a change arrives is cut short at its next checkpoint (`SourceContext.should_stop` is
    true while the runner is `dirty` or `off`), so the change is applied at once and the next
    cycle continues under it, instead of the old settings running on for minutes (a backfill
    posts for a long time). `source_builder` makes the Source for a start from the store (without it, only the
    `sources` given here can run, and sections cannot be validated).

    The listener's pauses are real time (`stop.wait`), never the injectable `sleep`, which tests
    use as a fake clock. `sleep` must return early when `stop` is set (e.g. `stop.wait`). `clock`, `sleep` and
    `restart_pause` are injectable for tests.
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
        source_builder: SourceBuilder | None = None,
        listen_poll: int = LISTEN_POLL,
        listen_gap: float = LISTEN_GAP,
        error_pause: float = ERROR_PAUSE,
    ) -> None:
        self._sources = list(sources)
        self._token = token
        self._admin = admin_chat_id  # the listener may set it live (a claim): `chats_changed`
        self._codes = SetupCodes(clock)
        self._db_path = db_path
        self._http = http
        self._stop = stop
        self._clock = clock
        self._custom_sleep = sleep is not None
        self._sleep: Callable[[float], None] = sleep if sleep is not None else self._wait
        self._restart_pause = restart_pause
        self._builder = source_builder
        self._listen_poll, self._listen_gap, self._error_pause = listen_poll, listen_gap, error_pause
        self._last_report: dict[str, float] = {}
        self._hub: TelegramHub | None = None
        self._dispatcher: Dispatcher = build_dispatcher(clock)
        self._runners: dict[str, _Runner] = {}  # the Sources that run now (or are starting)
        self._threads: list[threading.Thread] = []
        self._runners_lock = threading.Lock()  # guards `_runners`, `_threads` and `_closed`; no I/O
        # Held while a Source has no thread and its state is changed offline (`changed`, the end
        # of a thread), so no Source starts in between. Taken before `_runners_lock`, never inside.
        self._offline_lock = threading.Lock()
        self._closed: set[int] = set()
        self.ready = threading.Event()  # set once the listener and the Sources are started

    def _wait(self, seconds: float) -> None:
        self._stop.wait(seconds)

    def run(self) -> None:
        """Start up, run until `stop` is set, shut down. Startup errors (ConfigError,
        TelegramError) are raised before any thread runs."""
        chats = [use for s in self._sources for use in s.chat_uses()]
        hearted = numeric_chat_id(WatchStore.peek_chats(self._db_path).get(HEARTED_CHAT_KEY))
        if hearted is not None:  # the Hearted chat is checked and discovered like the others
            chats.append(ChatUse(hearted, "the Hearted chat", True))
        check_telegram(self._token, chats, self._http, self._sleep)
        db: sqlite3.Connection | None = None
        try:
            for source in self._sources:
                source.prepare(self._db_path, self._sleep)  # may migrate the state file
            # the Poster's connection is used by whichever thread holds the hub's lock
            db = sqlite3.connect(str(self._db_path), timeout=30.0, check_same_thread=False)
            db.execute("PRAGMA journal_mode=WAL")
            hub = TelegramHub(
                self._http, self._token, self._sleep, self._clock, PostStore(db),
                [*SOURCES, *(s.name for s in self._sources)],  # hearts of a Source that is off wait
                hearted_chat=self._hearted_chat_id, on_dismissed=self._source_dismissed,
                admin_chat=lambda: numeric_chat_id(self._admin),
            )
            hub.discover(u.chat_id for u in chats if u.target)
            hub.repair_dismissals()  # before the Sources start: they see the pending deletions
            self._hub = hub
            self._log_setup_code(hub)
            admin = numeric_chat_id(self._admin)
            if admin is not None:
                register_commands(hub, self._dispatcher, admin)
            listener = AdminListener(
                hub, self._db_path, self._admin, self._dispatcher, self._stop, self._wait,
                poll_timeout=self._listen_poll, gap=self._listen_gap,
                error_pause=self._error_pause, control=self, codes=self._codes,
                reporter=ChatReporter(
                    hub, make_inspector(self._token, self._http, self._sleep),
                    make_lookup(self._token, self._http, self._sleep)),
            )
            # the Sources first: the listener's start-up steps can send them changes (the
            # Hearted chat moved to its channel: copy the Hearted items), and a change for a
            # Source with no thread yet would start a second one beside it
            with self._runners_lock:
                for source in self._sources:
                    self._launch(source, prepared=True)
            listener_thread = threading.Thread(target=listener.run, name="admin-listener")
            listener_thread.start()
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

    def _source_dismissed(self, name: str) -> None:
        """A 💩 dismissed a Post of the Source (called from the hub with its lock held): the
        Source's thread wakes to delete it now, instead of at its next due cycle. A Source with no
        thread (no Watch, nothing followed) is started by `changed`, in a thread of its own: it
        takes locks that must not be taken under the hub's."""
        with self._runners_lock:
            runner = self._runners.get(name)
            if runner is not None:
                runner.wake.set()
                return
            if self._stop.is_set():
                return
            thread = threading.Thread(
                target=self.changed, args=(name,), name=f"dismissed-{name}", daemon=True)
            self._threads.append(thread)
            thread.start()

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

    def _log_setup_code(self, hub: TelegramHub) -> None:
        """No Admin chat yet: log a Setup code that claims it (the log is the root of trust; the
        code never goes to Telegram)."""
        if self._admin is not None:
            return
        try:
            bot = hub.bot_username()
        except TelegramError as exc:
            log.warning("could not read the bot's name (%s)", exc)
            bot = "<bot>"
        log.warning(
            "Setup: send /claim %s to @%s in the chat that should become the Admin chat "
            "(valid for 1 hour, once)", self._codes.issue(), bot)

    def _tell_admin(self, text: str, *, warning: bool = True) -> bool:
        """Send `text` to the Admin chat (a warning, or a plain message); with no Admin chat, or
        when Telegram fails, it is logged instead. True: nothing more to try (sent, or nobody to
        tell); False: Telegram failed. Never call it with `_runners_lock` held: it can sleep."""
        if self._admin is None or self._hub is None:
            log.warning("no admin chat configured; not reported: %s", text)
            return True
        try:
            if warning:
                self._hub.send_warning(self._admin, text)
            else:
                self._hub.send_message(self._admin, text)
        except TelegramError as exc:
            log.error("could not tell the admin chat: %s (%s)", text, exc)
            return False
        return True

    def _warn_all(self, problems: Sequence[str]) -> None:
        for problem in problems:
            self._tell_admin(problem)

    # ---- live changes (SourceControl) --------------------------------------------------------
    def changed(self, source: str, *changes: Change) -> None:
        if self._stop.is_set() or self._hub is None:
            return  # shutting down, or still starting up (the start reads the store anyway)
        problems: list[str] = []
        with self._offline_lock:  # a thread cannot end meanwhile, nor another start
            with self._runners_lock:
                runner = self._runners.get(source)
            if runner is None:  # nothing runs that could be inside a cycle: do it now
                problems = self._apply_offline(source, changes)
                section = self._section(source)
                if section and self._has_work(source, section):
                    self._start_switched_on(source, section)
            else:
                section = self._section(source)
                want = bool(section and self._has_work(source, section))
                with self._runners_lock:
                    with runner.lock:
                        mapped = _through_renames(runner.changes, changes)
                        runner.changes.extend(mapped)
                        if want:
                            runner.dirty = True
                    if want:
                        runner.off.clear()  # also takes back a stop it has not acted on yet
                    else:
                        runner.off.set()  # the thread stops; what is left is done when it has
                    runner.wake.set()
        self._warn_all(problems)

    def _has_work(self, source: str, section: Mapping[str, Any]) -> bool:
        """A Source runs while it has a Watch to poll, Hearted items to follow (their copies are
        sent and kept up to date: a Hearted item is re-checked and its Post edited whatever
        happens to its Watch, paused or removed) or a stopped Hearted copy in the Hearted chat
        to end."""
        if section.get(SOURCES[source].watch_key) or followed_count(self._db_path, source) > 0:
            return True
        if pending_dismissals(self._db_path, source) > 0:
            return True  # a Post a 💩 dismissed is still to be deleted
        chat = self._hearted_chat_id()
        return chat is not None and stopped_copies(self._db_path, source, chat) > 0

    def hearted_chat(self) -> HeartedChat | None:
        """The Hearted chat as it is stored now (None: not set): its id and, for Comments mode,
        its linked discussion group. Read fresh, so a change from the Admin chat shows at once;
        `chats_changed` has told the Poster about the channel's discussion group."""
        with WatchStore(self._db_path) as store:
            return store.hearted_chat()

    def _hearted_chat_id(self) -> int | None:
        chat = self.hearted_chat()
        return None if chat is None else chat.chat_id

    def chats_changed(self) -> None:
        """The Admin chat (a claim), the default chat or the Hearted chat changed in the store: warnings go to the
        new Admin chat, and every running Source reloads so that its Watches without a
        `chat_id` post to the new chats from their next cycle."""
        with WatchStore(self._db_path) as store:
            settings = store.chat_settings()
            stored = settings.get("admin_chat_id")
            default = settings.get("default_chat_id")
            hearted = settings.get(HEARTED_CHAT_KEY)
        if stored is not None:
            self._admin = stored
        for label, chat in (("default chat", default), ("Hearted chat", hearted)):
            if chat is not None and self._hub is not None:
                try:  # a channel with a linked group posts its descriptions as comments
                    self._hub.discover([chat])
                except ChatLookupError as exc:
                    log.warning("%s %s: %s", label, chat, exc)
        for name in SOURCES:
            if self.is_running(name) and self._section(name) is not None:
                self.changed(name)

    def copy_hearted(self) -> None:
        """The Hearted chat was set or changed: tell every Source to copy its Hearted items into
        it now. A Source that does not run is started when it follows items (`changed`)."""
        for name in SOURCES:
            if self._section(name) is not None:
                self.changed(name, Backfill())

    def _section(self, source: str) -> Mapping[str, Any] | None:
        with WatchStore(self._db_path) as store:
            return store.enabled_sections().get(source)

    def _apply_offline(self, source: str, changes: Sequence[Change | _Applied]) -> list[str]:
        """Do the changes that need no session, in order, for a Source with no thread (caller
        holds `_offline_lock`). A Reseed is done on the state file, so the next run of the
        Watch seeds it silently. Returns what did not work, for the Admin chat."""
        problems: list[str] = []
        renames: list[Rename] = []
        for change in changes:
            if isinstance(change, _Applied):
                continue
            change = _through(change, renames)
            if isinstance(change, Forget | Rename):
                if self._change_state(source, change, problems) and isinstance(change, Rename):
                    renames.append(change)
            elif isinstance(change, Reseed):
                try:
                    reseed_watch_state(self._db_path, source, change.watch)
                except (StateError, sqlite3.Error) as exc:
                    problems.append(
                        f"{source}: '{change.watch}' could not be marked for a new start "
                        f"({exc}); it may post all its results.")
        return problems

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
        if self._hub is not None and isinstance(change, Rename):
            # hearts waiting for the Source still carry the old name (a removed Watch's hearts
            # stay: Hearted belongs to the item, which stays followed)
            self._hub.rename_hearts(source, change.old, change.new)
        return True

    def _start_switched_on(self, name: str, section: Mapping[str, Any]) -> None:
        """Start the thread of a Source that has just been switched on (or got its first
        Watch). Its startup steps run in that thread."""
        if self._builder is None:
            log.warning("%s should run now, but no source builder is configured", name)
            return
        try:
            source = self._builder(name, section)
        except ConfigError as exc:
            log.error("cannot start %s: %s", name, exc)
            return
        with self._runners_lock:
            if not self._stop.is_set():  # `_join_sources` has taken the threads: no launch after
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
        live = self._live(source)
        try:
            lines = (live or built).check_watch(section, name, self._sleep)
            lines += self._check_chats(built, source)
        finally:
            self._discard(built)
        return lines

    def _live(self, source: str) -> Source | None:
        with self._runners_lock:
            runner = self._runners.get(source)
        return runner.source if runner is not None else None

    def suggest_places(self, source: str, query: str) -> list[Place]:
        """The Source's places for a city name, through the running Source (its client, its
        back-off) or, when it does not run, one built from its stored section for the purpose."""
        return self._ask_source(source, [], lambda src: src.suggest_places(query, self._sleep))

    def category_tree(self, source: str) -> dict[int, CategoryNode]:
        """The Source's categories, like `suggest_places` through the running Source or one
        built for the purpose."""
        return self._ask_source(source, {}, lambda src: src.category_tree(self._sleep))

    def _ask_source[T](self, source: str, nothing: T, ask: Callable[[Source], T]) -> T:
        """`ask` the running Source, or a Source built from the stored section just for it
        (`nothing` when this Orchestrator has no builder)."""
        live = self._live(source)
        if live is not None:
            return ask(live)
        if self._builder is None:
            return nothing
        with WatchStore(self._db_path) as store:
            section = store.all_sections().get(source, {})
        built = self._builder(source, section)
        try:
            return ask(built)
        finally:
            self._discard(built)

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
            if not runner.prepared and not self._startup_steps(runner):
                return
            while True:
                if (self._stop.is_set() or runner.off.is_set()) and self._retire(runner):
                    return
                try:
                    self._serve(runner)
                except Exception as exc:  # noqa: BLE001 - one Source must never take the process down
                    log.exception("source %s crashed; restarting in %.0fs", source.name,
                                  self._restart_pause)
                    self._report_crash(source, exc)
                    self._idle(runner, self._restart_pause)
        finally:
            self._retire(runner, force=True)
            self._close_once(source)

    def _retire(self, runner: _Runner, *, force: bool = False) -> bool:
        """The thread ends: it leaves `_runners`, and whole-Watch changes that reached it too
        late for its last gap are done now (no cycle can be running; no Source starts meanwhile).
        False, nothing done, when it is not to end after all (`changed` took back the stop)."""
        name = runner.source.name
        with self._offline_lock:
            with self._runners_lock:  # decided here: `changed` cannot miss it
                if not (force or self._stop.is_set() or runner.off.is_set()):
                    return False
                if self._runners.get(name) is not runner:
                    return True
                del self._runners[name]
                with runner.lock:
                    left, runner.changes = runner.changes, []
            problems = self._apply_offline(name, left)
        self._warn_all(problems)
        return True

    def _startup_steps(self, runner: _Runner) -> bool:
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
            self._tell_admin(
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
        def should_stop() -> bool:
            # a pending change cuts the running cycle short (read without the lock: the flags
            # only ever flip, and a late read just means one more item)
            return self._stop.is_set() or runner.off.is_set() or runner.dirty

        def stop_reason() -> str:
            return "shutting down" if self._stop.is_set() else "settings changed"

        ctx = SourceContext(
            self._db_path, hub.view(source.name), self._clock, self._sleep, should_stop,
            stop_reason, self._hearted_chat_id,
        )
        session = source.open(ctx)
        try:
            hub.set_download(source.name, session.download)
            while True:
                runner.wake.clear()  # before the flags are read: a later set is not lost
                if self._stop.is_set() or runner.off.is_set():
                    return  # between cycles
                self._apply_pending(runner, session)
                # 💩 on a Post: it goes at once (a 💩 wakes the thread), not at the next due
                # cycle, and in a due cycle before that cycle looks at it
                hub.end_dismissed(source.name)
                wait = session.due_at() - self._clock()
                if wait > 0:
                    self._idle(runner, min(wait, MAX_IDLE))
                    continue
                self._hand_over_hearts(hub, source, session)
                session.poll()
                if not should_stop():  # else the change comes first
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
                        self._warn_all(problems)
                        continue
                    queue[0] = head = _Applied(head)
                    if isinstance(head.change, Rename):  # what came in since is about the new name
                        with runner.lock:
                            runner.changes[:] = _through_renames([head.change], runner.changes)
                    self._after_state_change(name, head.change)
                self._reload(runner, session, [head.change])
                queue.pop(0)
        except ConfigError as exc:
            log.warning("%s: changed configuration not applied: %s", name, exc)
            self._tell_admin(f"{name}: the changed configuration was not applied ({exc}). "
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
        if section is None:  # switched off meanwhile: the loop stops at its next turn
            for change in changes:  # a Reseed still has to happen, on the state file
                if isinstance(change, Reseed):
                    self._warn_all(self._apply_offline(name, [change]))
            return
        session.apply_changes(section, changes)
        if not self._has_work(name, section):
            runner.off.set()  # no Watch left (removed or paused) and nothing Hearted to follow

    def _after_state_change(self, source: str, change: Forget | Rename) -> None:
        """Tell the Admin chat that a change made between two cycles is done."""
        self._tell_admin(
            f"{source}: removed '{change.watch}' and its state." if isinstance(change, Forget)
            else f"{source}: renamed '{change.old}' to '{change.new}'.", warning=False)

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
        if self._tell_admin(text):  # a failed send is tried again at the next crash
            self._last_report[source.name] = now


def _through(change: Change, renames: Sequence[Rename]) -> Change:
    """`change` as it reads after the pending `renames` are done: a Watch that is about to get
    a new name is addressed by that name."""
    for rename in renames:
        if isinstance(change, Rename):
            if change.old == rename.old:
                change = replace(change, old=rename.new)
        elif not isinstance(change, Backfill) and change.watch == rename.old:
            change = replace(change, watch=rename.new)
    return change


def _through_renames(
    pending: Sequence[Change | _Applied], changes: Sequence[Change | _Applied]
) -> list[Change | _Applied]:
    """`changes` mapped through the Renames that are still waiting in `pending` and those
    that come earlier in `changes` itself (a Watch changed by its old name after a /rename)."""
    renames = [c for c in pending if isinstance(c, Rename)]
    out: list[Change | _Applied] = []
    for change in changes:
        if isinstance(change, _Applied):
            out.append(change)
            continue
        mapped = _through(change, renames)
        out.append(mapped)
        if isinstance(mapped, Rename):
            renames.append(mapped)
    return out
