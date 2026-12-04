"""The Source registry: everything that differs per Source, in one entry each.

Adding a Source means adding one `SourceSpec` to `SOURCES` (and its module): its name and title,
the key of its section that holds the Watches, the keys of a Watch that make the Source read
something else (a change re-seeds the Watch), its parser, its builder and its state operations.
No other module switches on a Source name.

Layering: `watchstore` and `config` import this module, so it imports nothing of the watcher
package at load time, and the crawler packages only inside the functions that need them.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from .config import WatcherConfig
    from .source import Source

# (section, WatcherConfig, require_watches) -> the Source's parsed config; ConfigError if wrong
Parser = Callable[["WatcherConfig", Any, bool], Any]
# (parsed config, transport, parse: section -> parsed config) -> the Source
Builder = Callable[
    [Any, httpx.BaseTransport | None, Callable[[Mapping[str, Any]], Any]], "Source"
]


@dataclass(frozen=True)
class SourceSpec:
    name: str
    title: str  # what the Admin chat calls it
    watch_key: str  # the key of the Source's section that holds its Watches
    # the keys of a Watch that decide what the Source reads from the site: a change re-seeds
    # the Watch
    fetch_keys: tuple[str, ...]
    parse: Parser
    build: Builder
    # state operations (see `watcher.state`); `forget` and `rename` run inside the caller's
    # transaction, `reseed` opens its own store
    forget: Callable[[sqlite3.Connection, str], None]
    rename: Callable[[sqlite3.Connection, str, str], None]
    reseed: Callable[[Path, str], None]


def _parse_kleinanzeigen(config: WatcherConfig, section: Any, require_watches: bool) -> Any:
    from ka_crawler.config import parse_kleinanzeigen

    return parse_kleinanzeigen(
        section, default_chat_id=config.default_chat_id,
        admin_chat_id=config.admin_chat_id, bot_token=config.bot_token,
        require_watches=require_watches,
    )


def _build_kleinanzeigen(
    parsed: Any, transport: httpx.BaseTransport | None,
    parse: Callable[[Mapping[str, Any]], Any],
) -> Source:
    from .kleinanzeigen import KleinanzeigenSource

    return KleinanzeigenSource(parsed, transport=transport, parse=parse)


def _forget_kleinanzeigen(db: sqlite3.Connection, name: str) -> None:
    from ka_crawler.store import forget_search

    forget_search(db, name)


def _rename_kleinanzeigen(db: sqlite3.Connection, old: str, new: str) -> None:
    from ka_crawler.store import rename_search

    rename_search(db, old, new)


def _reseed_kleinanzeigen(db_path: Path, name: str) -> None:
    from ka_crawler.store import Store

    store = Store(db_path)
    try:
        store.reseed(name)
    finally:
        store.close()


def _parse_mydealz(config: WatcherConfig, section: Any, require_watches: bool) -> Any:
    from md_crawler.config import parse_mydealz

    return parse_mydealz(
        section, default_chat_id=config.default_chat_id,
        admin_chat_id=config.admin_chat_id, require_watches=require_watches,
    )


def _build_mydealz(
    parsed: Any, transport: httpx.BaseTransport | None,
    parse: Callable[[Mapping[str, Any]], Any],
) -> Source:
    from .mydealz import MydealzSource

    return MydealzSource(parsed, transport=transport, parse=parse)


def _forget_mydealz(db: sqlite3.Connection, name: str) -> None:
    from md_crawler.store import forget_mydealz_watch

    forget_mydealz_watch(db, name)


def _rename_mydealz(db: sqlite3.Connection, old: str, new: str) -> None:
    from md_crawler.store import rename_mydealz_watch

    rename_mydealz_watch(db, old, new)


def _reseed_mydealz(db_path: Path, name: str) -> None:
    from md_crawler.store import Store

    store = Store(db_path)
    try:
        store.reseed(name)
    finally:
        store.close()


# in this order the Sources are built and the Admin chat lists them
SOURCES: dict[str, SourceSpec] = {spec.name: spec for spec in (
    SourceSpec(
        name="kleinanzeigen", title="Kleinanzeigen", watch_key="searches",
        fetch_keys=("term", "location", "location_id", "radius_km", "categories"),
        parse=_parse_kleinanzeigen, build=_build_kleinanzeigen,
        forget=_forget_kleinanzeigen, rename=_rename_kleinanzeigen,
        reseed=_reseed_kleinanzeigen,
    ),
    SourceSpec(
        # mydealz reads the same pages for every Watch, so no fetch keys
        name="mydealz", title="mydealz", watch_key="watches", fetch_keys=(),
        parse=_parse_mydealz, build=_build_mydealz,
        forget=_forget_mydealz, rename=_rename_mydealz, reseed=_reseed_mydealz,
    ),
)}


def source_title(source: str) -> str:
    """The Source's title; an unknown name stands for itself."""
    spec = SOURCES.get(source)
    return spec.title if spec else source
