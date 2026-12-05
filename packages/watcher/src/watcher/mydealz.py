"""The mydealz Source: `md_crawler`'s cycle, driven by the Orchestrator."""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
from md_crawler.client import MdClient
from md_crawler.config import Config
from md_crawler.cycle import MdState, run_cycle, run_recheck
from md_crawler.posting import SOURCE, chat_uses
from md_crawler.store import Store
from tgpost import ChatUse
from watchconfig import ConfigError

from .source import CategoryNode, Change, Forget, Heart, Place, PostCurrent, Reseed, Rename, SourceContext, SourceSession
from .progress import PostCurrentStatus
from .watchstore import WatchStore

log = logging.getLogger(__name__)

JITTER = 0.2  # each wait is the interval +-20 %


@dataclass
class _Schedule:
    next_due: float = 0.0  # survives a restart of the session
    state: MdState = field(default_factory=MdState)  # block back-off, warning times: ditto
    rng: random.Random = field(default_factory=random.Random)
    status: PostCurrentStatus = field(default_factory=PostCurrentStatus)  # the status messages: ditto


class MydealzSource:
    name = SOURCE

    def __init__(
        self, config: Config, *, transport: httpx.BaseTransport | None = None,
        parse: Callable[[Mapping[str, Any]], Config] | None = None,
    ) -> None:
        """`parse` turns a section from the store into a `Config` (the config file's parser);
        without it the Source cannot reload its Watches."""
        self._config = config
        self._parse = parse
        self._transport = transport
        self._http: httpx.Client | None = None
        self._schedule = _Schedule()

    def chat_uses(self) -> Sequence[ChatUse]:
        return chat_uses(self._config)

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=30.0, follow_redirects=True, transport=self._transport)

    def prepare(self, db_path: Path, sleep: Callable[[float], None]) -> None:
        for watch in self._config.watches:
            log.info("mydealz watch %s: %s", watch.name, watch.describe())
        self._http = self._client()
        store = Store(db_path)  # creates the tables before any thread uses them
        try:
            store.make_rechecks_due()  # once per service start, not per session
        finally:
            store.close()

    def close(self) -> None:
        if self._http is not None:
            self._http.close()

    def check_watch(
        self, section: Mapping[str, Any], name: str, sleep: Callable[[float], None]
    ) -> list[str]:
        """Nothing here needs the site: the parser is the whole check (chats are the
        Orchestrator's)."""
        if self._parse is None:
            raise RuntimeError("this Source was built without a parser and cannot check Watches")
        parsed = self._parse(section)
        if not any(w.name == name for w in parsed.watches):
            raise ConfigError(f"Watch '{name}' is not in the section")
        return []

    def suggest_places(self, query: str, sleep: Callable[[float], None]) -> list[Place]:
        raise ConfigError("mydealz has no locations")

    def category_tree(self, sleep: Callable[[float], None]) -> dict[int, CategoryNode]:
        raise ConfigError("mydealz has no categories")

    def reload(self, section: Mapping[str, Any]) -> Config:
        """The configuration of a changed section; from now on also what new sessions start
        with. Raises `ConfigError` and leaves the old one when the section is invalid."""
        if self._parse is None:
            raise RuntimeError("this Source was built without a parser and cannot reload")
        self._config = self._parse(section)
        return self._config

    def open(self, ctx: SourceContext) -> SourceSession:
        assert self._http is not None, "prepare() first"
        store = Store(ctx.db_path)
        store.resync_hearts()  # Hearts given while the watcher was down
        self._schedule.status.bind(ctx.telegram, ctx.clock)
        return _Session(self, self._config, store, self._http, self._schedule, ctx)

    def dry_run(
        self, *, sleep: Callable[[float], None], out: Callable[[str], None]
    ) -> None:
        store = Store(":memory:")
        try:
            with self._client() as http:
                run_cycle(self._config, store, http, poster=None, dry_run=True, out=out,
                          sleep=sleep)
        finally:
            store.close()


class _Session:
    def __init__(
        self, source: MydealzSource, config: Config, store: Store, http: httpx.Client,
        schedule: _Schedule, ctx: SourceContext,
    ) -> None:
        self._source = source
        self._config, self._store, self._http = config, store, http
        self._schedule, self._ctx = schedule, ctx
        self._blocked = False  # the last poll was blocked: no re-check this cycle
        self._paused = self._read_paused()
        self._client = MdClient(http, ctx.sleep)

    def due_at(self) -> float:
        return self._schedule.next_due

    def apply_hearts(self, hearts: Sequence[Heart]) -> None:
        for heart in hearts:
            self._store.on_hearted(heart.key, heart.hearted)

    def _read_paused(self) -> frozenset[str]:
        """The paused Watches are not in the config, but their Hearted Threads must not be
        stopped for that (resuming brings them back): they are skipped, not re-checked."""
        with WatchStore(self._ctx.db_path) as store:
            return frozenset(store.paused_names("mydealz"))

    def apply_changes(self, section: Mapping[str, Any], changes: Sequence[Change]) -> None:
        self._config = self._source.reload(section)  # e.g. a new interval: used by the next poll
        self._paused = self._read_paused()
        for change in changes:
            if isinstance(change, Reseed):
                self._store.reseed(change.watch)  # the next poll records the Threads silently
                self._wake()
            elif isinstance(change, PostCurrent):
                self._schedule.state.post_current.add(change.watch)
                self._schedule.status.request(change.watch, change.status)
                self._wake()
            elif isinstance(change, Forget):
                self._move_state(change.watch, None)
            elif isinstance(change, Rename):
                self._move_state(change.old, change.new)
            else:
                log.warning("mydealz: %r is not supported yet", change)

    def _move_state(self, old: str, new: str | None) -> None:
        """What the session keeps for a Watch in memory follows a rename, or goes with a
        removal (the stored state was changed by the Orchestrator already)."""
        state = self._schedule.state
        self._schedule.status.move(old, new)
        if old in state.post_current:
            state.post_current.discard(old)
            if new is not None:
                state.post_current.add(new)

    def _wake(self) -> None:
        """Poll at the next turn instead of at the interval (not while the site blocks us)."""
        if self._schedule.state.failures == 0:
            self._schedule.next_due = 0.0

    def poll(self) -> None:
        cfg = self._config
        retry_after: float | None = None
        cut = False
        try:
            report = run_cycle(
                cfg, self._store, self._http, poster=self._ctx.telegram,
                state=self._schedule.state, clock=self._ctx.clock, sleep=self._ctx.sleep,
                progress=self._schedule.status, should_stop=self._ctx.should_stop,
                stop_reason=self._ctx.stop_reason,
            )
            retry_after, cut = report.retry_after, report.stopped
        finally:  # whatever happened, the next poll is one (jittered) interval away,
            # or the block back-off away when the site refused us
            wait = cfg.interval * self._schedule.rng.uniform(1 - JITTER, 1 + JITTER)
            self._blocked = retry_after is not None
            if retry_after is not None:
                wait = max(wait, retry_after)
            self._schedule.next_due = self._ctx.clock() + wait
        if cut:  # cut short by a change: what is left is polled at the next turn
            self._wake()

    def recheck(self) -> None:
        """Re-check the Hearted Threads that are due (a few per cycle), unless the poll of this
        cycle was blocked: the site is not asked for more then."""
        if self._blocked:
            self._blocked = False
            return
        report = run_recheck(
            self._config, self._store, self._http, poster=self._ctx.telegram, now=time.time,
            state=self._schedule.state, clock=self._ctx.clock, sleep=self._ctx.sleep,
            rng=self._schedule.rng, skip=self._paused, should_stop=self._ctx.should_stop,
        )
        if report.retry_after is not None:  # blocked: the list polls back off as well
            self._schedule.next_due = max(
                self._schedule.next_due, self._ctx.clock() + report.retry_after)

    def download(self, url: str) -> bytes:
        return self._client.download(url)

    def close(self) -> None:
        self._store.close()
