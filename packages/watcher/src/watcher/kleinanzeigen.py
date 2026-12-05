"""The Kleinanzeigen Source: `ka_crawler`'s cycle, driven by the Orchestrator."""

from __future__ import annotations

import dataclasses
import logging
import random
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
from ka_crawler.categories import blocked_message, fetch_category_tree, resolve_categories
from ka_crawler.client import Blocked, FetchError, KaClient
from ka_crawler.config import Config
from ka_crawler.cycle import RuntimeState, run_cycle
from ka_crawler.location import resolve_locations, suggest_locations
from ka_crawler.posting import SOURCE, chat_uses, photo_download_url
from ka_crawler.store import Store
from tgpost import ChatUse
from watchconfig import ConfigError

from .source import Backfill, CategoryNode, Change, Forget, Heart, Place, PostCurrent, Reseed, Rename, SourceContext, SourceSession
from .progress import PostCurrentStatus

log = logging.getLogger(__name__)


class KleinanzeigenSource:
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
        self._ka: KaClient | None = None
        self._client_lock = threading.Lock()  # `prepare` and an Admin chat check may race
        self._state = RuntimeState()  # survives a restart: back-off and next-due times
        self._status = PostCurrentStatus()  # ditto: the status messages of pending requests
        self._rng = random.Random()
        self._clock: Callable[[], float] = time.monotonic  # the running session's clock, once open

    def chat_uses(self) -> Sequence[ChatUse]:
        return chat_uses(self._config)

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=30.0, follow_redirects=True, transport=self._transport)

    def _record_blocked(self) -> None:
        """The site blocked a request of the Source: back every search off."""
        self._state.record_blocked(
            [s.name for s in self._config.searches], self._clock(), self._config.backoff_max)
        self._state.record_hearted_blocked(self._clock(), self._config.backoff_max)

    def _resolve(self, ka: KaClient, config: Config | None = None) -> Config:
        config = self._config if config is None else config
        return resolve_categories(resolve_locations(config, ka), ka)

    def reload(self, section: Mapping[str, Any]) -> Config:
        """The configuration of a changed section, places and categories resolved through this
        Source's client; from now on also what new sessions start with. Raises `ConfigError`
        and leaves the old configuration when the section is invalid."""
        assert self._ka is not None, "prepare() first"
        if self._parse is None:
            raise RuntimeError("this Source was built without a parser and cannot reload")
        self._config = self._resolve(self._ka, self._parse(section))
        return self._config

    def _ensure_client(self, sleep: Callable[[float], None]) -> KaClient:
        with self._client_lock:
            if self._ka is None:
                self._http = self._client()
                self._ka = KaClient(self._http, sleep)  # one politeness state for the whole run
            return self._ka

    def _refuse_while_backing_off(self) -> None:
        # The Source thread owns the back-off: while it backs off after a block, the site is not
        # asked for anything more, and neither does a check.
        if self._state.backing_off():
            raise ConfigError(
                "Kleinanzeigen is blocking requests at the moment and the Source is backing "
                "off; the location and category checks would only make that worse. Try again "
                "later.")

    def suggest_places(self, query: str, sleep: Callable[[float], None]) -> list[Place]:
        self._refuse_while_backing_off()
        ka = self._ensure_client(sleep)
        try:
            return [Place(i, label) for i, label in suggest_locations(ka, query)]
        except Blocked as exc:
            self._record_blocked()
            raise ConfigError(
                f"the location lookup for '{query}' was blocked by Kleinanzeigen ({exc}); "
                "try again later") from exc
        except FetchError as exc:
            raise ConfigError(f"could not look up the location '{query}': {exc}") from exc

    def category_tree(self, sleep: Callable[[float], None]) -> dict[int, CategoryNode]:
        self._refuse_while_backing_off()
        ka = self._ensure_client(sleep)
        try:
            tree = fetch_category_tree(ka)
        except Blocked as exc:
            self._record_blocked()
            raise ConfigError(blocked_message(exc)) from exc
        return {i: CategoryNode(c.id, c.name, c.parent) for i, c in tree.items()}

    def check_watch(
        self, section: Mapping[str, Any], name: str, sleep: Callable[[float], None]
    ) -> list[str]:
        if self._parse is None:
            raise RuntimeError("this Source was built without a parser and cannot check Watches")
        parsed = self._parse(section)
        search = next((s for s in parsed.searches if s.name == name), None)
        if search is None:
            raise ConfigError(f"Watch '{name}' is not in the section")
        self._refuse_while_backing_off()
        try:
            resolved = self._resolve(
                self._ensure_client(sleep), dataclasses.replace(parsed, searches=(search,))
            ).searches[0]
        except ConfigError as exc:
            if isinstance(exc.__cause__, Blocked):  # the Source backs off too, not only this check
                self._record_blocked()
            raise
        lines = []
        if search.location is not None and search.location_id is None:
            lines.append(f"{search.location} → {resolved.location_id} ({resolved.location_label})")
        elif search.location_id is not None:
            lines.append(f"location id {search.location_id}")
        if search.categories.include or search.categories.exclude:
            lines.append("category ids OK")
        return lines

    def prepare(self, db_path: Path, sleep: Callable[[float], None]) -> None:
        self._ensure_client(sleep)
        assert self._ka is not None
        self._config = self._resolve(self._ka)
        Store(db_path).close()  # create / migrate the tables before any thread uses them

    def close(self) -> None:
        if self._http is not None:
            self._http.close()

    def open(self, ctx: SourceContext) -> SourceSession:
        assert self._http is not None and self._ka is not None, "prepare() first"
        self._clock = ctx.clock
        self._status.bind(ctx.telegram, ctx.clock)
        store = Store(ctx.db_path)
        store.resync_watched()
        return _Session(self, self._config, store, self._http, self._ka, self._state, self._rng, ctx)

    @property
    def status(self) -> PostCurrentStatus:
        return self._status

    def dry_run(
        self, *, sleep: Callable[[float], None], out: Callable[[str], None]
    ) -> None:
        with self._client() as http:
            ka = KaClient(http, sleep)
            config = self._resolve(ka)
            run_cycle(config, Store(":memory:"), http, clock=time.monotonic, sleep=sleep,
                      dry_run=True, ka=ka, out=out)


class _Session:
    def __init__(
        self, source: KleinanzeigenSource, config: Config, store: Store, http: httpx.Client,
        ka: KaClient, state: RuntimeState, rng: random.Random, ctx: SourceContext,
    ) -> None:
        self._source = source
        self._config, self._store, self._http, self._ka = config, store, http, ka
        self._state, self._rng, self._ctx = state, rng, ctx
        self._backfill = False  # the Hearted chat changed: copy the Hearted items at once

    def due_at(self) -> float:
        if self._backfill:
            return 0.0
        # the searches, and the re-check of the Hearted listings on its own schedule (it goes on
        # with no search at all: a Hearted item is followed whatever happens to its Watch)
        return min([self._state.for_search(s.name).next_due for s in self._config.searches]
                   + [self._state.hearted.next_due])

    def apply_changes(self, section: Mapping[str, Any], changes: Sequence[Change]) -> None:
        self._config = self._source.reload(section)
        for change in changes:
            if isinstance(change, Reseed):
                self._reseed(change.watch)
            elif isinstance(change, PostCurrent):
                self._state.post_current.add(change.watch)
                self._source.status.request(change.watch, change.status)
                self._wake(change.watch)
            elif isinstance(change, Forget):
                self._move_state(change.watch, None)
            elif isinstance(change, Rename):
                self._move_state(change.old, change.new)
            elif isinstance(change, Backfill):
                self._backfill = True
            else:
                log.warning("kleinanzeigen: %r is not supported yet", change)

    def _move_state(self, old: str, new: str | None) -> None:
        """What the session keeps for a search in memory follows a rename, or goes with a
        removal (the stored state was changed by the Orchestrator already)."""
        st = self._state
        self._source.status.move(old, new)
        schedule = st.searches.pop(old, None)
        if new is not None and schedule is not None:
            st.searches[new] = schedule
        if old in st.post_current:
            st.post_current.discard(old)
            if new is not None:
                st.post_current.add(new)

    def _reseed(self, name: str) -> None:
        """Seed the search silently again at its next scan, like a first run."""
        self._store.reseed(name)
        self._wake(name)

    def _wake(self, name: str) -> None:
        """Scan the search at the next turn instead of at its schedule (not while the site
        blocks it: the back-off stands)."""
        st = self._state.for_search(name)
        if st.failures == 0:
            st.next_due = 0.0

    def apply_hearts(self, hearts: Sequence[Heart]) -> None:
        for heart in hearts:
            self._store.on_hearted(heart.key, heart.hearted)

    def poll(self) -> None:
        try:
            run_cycle(
                self._config, self._store, self._http, clock=self._ctx.clock, sleep=self._ctx.sleep,
                state=self._state, rng=self._rng, ka=self._ka, should_stop=self._ctx.should_stop,
                stop_reason=self._ctx.stop_reason,
                poster=self._ctx.telegram, poll_hearts=False, progress=self._source.status,
                hearted_chat=self._ctx.hearted_chat,
            )
        finally:
            # a cycle cut short by a change goes on with the copies at the next turn; one that
            # finished (or failed) leaves the rest to the normal schedule: no busy loop
            self._backfill = self._backfill and self._ctx.should_stop()

    def recheck(self) -> None:
        """Nothing to do: a cycle re-checks the Hearted listings itself, on `hearted_interval`."""

    def download(self, url: str) -> bytes:
        return self._ka.download(photo_download_url(url))

    def close(self) -> None:
        self._store.close()
