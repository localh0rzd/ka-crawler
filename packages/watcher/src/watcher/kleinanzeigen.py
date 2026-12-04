"""The Kleinanzeigen Source: `ka_crawler`'s cycle, driven by the Orchestrator."""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Sequence
from pathlib import Path

import httpx
from ka_crawler.categories import resolve_categories
from ka_crawler.client import KaClient
from ka_crawler.config import Config
from ka_crawler.cycle import RuntimeState, run_cycle
from ka_crawler.location import resolve_locations
from ka_crawler.posting import SOURCE, chat_uses, photo_download_url
from ka_crawler.store import Store
from tgpost import ChatUse

from .source import Heart, SourceContext, SourceSession


class KleinanzeigenSource:
    name = SOURCE

    def __init__(
        self, config: Config, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._config = config
        self._transport = transport
        self._http: httpx.Client | None = None
        self._ka: KaClient | None = None
        self._state = RuntimeState()  # survives a restart: back-off and next-due times
        self._rng = random.Random()

    def chat_uses(self) -> Sequence[ChatUse]:
        return chat_uses(self._config)

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=30.0, follow_redirects=True, transport=self._transport)

    def _resolve(self, ka: KaClient) -> Config:
        return resolve_categories(resolve_locations(self._config, ka), ka)

    def prepare(self, db_path: Path, sleep: Callable[[float], None]) -> None:
        self._http = self._client()
        self._ka = KaClient(self._http, sleep)  # one politeness state for the whole run
        self._config = self._resolve(self._ka)
        Store(db_path).close()  # create / migrate the tables before any thread uses them

    def close(self) -> None:
        if self._http is not None:
            self._http.close()

    def open(self, ctx: SourceContext) -> SourceSession:
        assert self._http is not None and self._ka is not None, "prepare() first"
        store = Store(ctx.db_path)
        store.resync_watched()
        return _Session(self._config, store, self._http, self._ka, self._state, self._rng, ctx)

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
        self, config: Config, store: Store, http: httpx.Client, ka: KaClient,
        state: RuntimeState, rng: random.Random, ctx: SourceContext,
    ) -> None:
        self._config, self._store, self._http, self._ka = config, store, http, ka
        self._state, self._rng, self._ctx = state, rng, ctx

    def due_at(self) -> float:
        return min(self._state.for_search(s.name).next_due for s in self._config.searches)

    def apply_hearts(self, hearts: Sequence[Heart]) -> None:
        for heart in hearts:
            self._store.on_hearted(heart.key, heart.hearted)

    def poll(self) -> None:
        run_cycle(
            self._config, self._store, self._http, clock=self._ctx.clock, sleep=self._ctx.sleep,
            state=self._state, rng=self._rng, ka=self._ka, should_stop=self._ctx.should_stop,
            poster=self._ctx.telegram, poll_hearts=False,
        )

    def recheck(self) -> None:
        """Nothing to do: a cycle re-fetches the Hearted listings of every search it polls,
        because their changes can come with the results page it just read."""

    def download(self, url: str) -> bytes:
        return self._ka.download(photo_download_url(url))

    def close(self) -> None:
        self._store.close()
