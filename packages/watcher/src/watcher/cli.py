"""Command line entry point: `watcher`."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import httpx
from tgpost import ChatLookupError, TelegramConfigError, check_telegram
from watchconfig import ConfigError

from .config import (
    SourceConfigs, WatcherConfig, import_pending, load_config, load_sources, parse_source,
    with_chats, with_stored_chats,
)
from .logsetup import setup_logging
from .orchestrator import Orchestrator
from .source import Source
from .sources import SOURCES

log = logging.getLogger(__name__)


def _make_source(
    config: WatcherConfig, name: str, parsed: Any, transport: httpx.BaseTransport | None,
    db_path: Path | None = None,
) -> Source:
    def parse(section: Mapping[str, Any]) -> Any:
        # with a database, the chats are read from it each time: a claim moves the Admin chat
        # while the process runs, and a reload must see it
        now = with_stored_chats(config, db_path) if db_path is not None else config
        return parse_source(now, name, section)

    return SOURCES[name].build(parsed, transport, parse)


def source_builder(
    config: WatcherConfig, transport: httpx.BaseTransport | None, db_path: Path | None = None,
) -> Callable[[str, Mapping[str, Any]], Source]:
    """Builds a Source from its section (of the database, or typed in the Admin chat). Raises
    `ConfigError` for an invalid section. With `db_path`, the chats are those the database has
    when the Source is built or reloaded."""
    def build(name: str, section: Mapping[str, Any]) -> Source:
        now = with_stored_chats(config, db_path) if db_path is not None else config
        return _make_source(now, name, parse_source(now, name, section), transport, db_path)

    return build


def build_sources(
    config: WatcherConfig, configs: SourceConfigs, transport: httpx.BaseTransport | None
) -> list[Source]:
    return [
        _make_source(config, name, parsed, transport) for name in SOURCES
        if (parsed := getattr(configs, name)) is not None
    ]


def main(
    argv: list[str] | None = None, *, transport: httpx.BaseTransport | None = None
) -> int:
    parser = argparse.ArgumentParser(prog="watcher", description=__doc__)
    parser.add_argument(
        "-c", "--config", type=Path,
        default=Path(os.environ.get("WATCHER_CONFIG", "config.yaml")),
        help="config file (env WATCHER_CONFIG, default config.yaml)",
    )
    parser.add_argument(
        "--db", type=Path,
        default=Path(os.environ.get("WATCHER_DB", "watcher.db")),
        help="SQLite state file (env WATCHER_DB, default watcher.db)",
    )
    parser.add_argument(
        "--once", action="store_true",
        help="dry run: one cycle of every Source (or of --source), print matches, nothing "
             "sent, no state written; Watches come from --db, or from the config file when "
             "the database is missing or empty; the Telegram setup is checked only if "
             "TELEGRAM_BOT_TOKEN is set",
    )
    parser.add_argument(
        "--source", metavar="NAME",
        help="with --once: dry-run only this Source (kleinanzeigen or mydealz)",
    )
    args = parser.parse_args(argv)
    if args.source is not None and not args.once:
        parser.error("--source needs --once")
    setup_logging()
    try:
        config = load_config(args.config, os.environ, require_token=not args.once)
        # the database is only read here: the one-time import of the YAML sections waits for
        # the Telegram check (the state file must not exist before it passes)
        configs = load_sources(config, args.db, read_only=args.once)
        config = with_chats(config, configs.chats)  # the Admin chat and default chat of the database
        sources = build_sources(config, configs, transport)
        if args.source is not None:
            names = [s.name for s in sources]
            if args.source not in names:
                raise ConfigError(
                    f"--source {args.source}: not a configured Source "
                    f"(configured: {', '.join(names) or 'none'})"
                )
            sources = [s for s in sources if s.name == args.source]
        if args.once:
            return _dry_run(config, sources, transport)
        assert config.bot_token is not None
        # SIGTERM/SIGINT only set a flag; the loops stop between listings, never mid-send.
        stop = threading.Event()
        old = {sig: signal.signal(sig, lambda *_: stop.set())
               for sig in (signal.SIGTERM, signal.SIGINT)}
        try:
            with httpx.Client(timeout=30.0, follow_redirects=True, transport=transport) as http:
                Orchestrator(
                    sources, token=config.bot_token, admin_chat_id=config.admin_chat_id,
                    db_path=args.db, http=http, stop=stop,
                    before_prepare=lambda: import_pending(configs, args.db),
                    source_builder=source_builder(config, transport, args.db),
                    start_warning=ignored_sections_warning(
                        configs.ignored_yaml, args.config, configs.chats.ignored),
                ).run()
        finally:
            for sig, handler in old.items():
                signal.signal(sig, handler)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    except (ChatLookupError, TelegramConfigError) as exc:
        print(f"startup error: {exc}", file=sys.stderr)
        return 2
    return 0


def ignored_sections_warning(
    ignored: tuple[str, ...], config_path: Path, ignored_chats: tuple[str, ...] = ()
) -> str | None:
    """The one Admin chat message of a start whose config file still has Source sections or
    chat ids that were imported on an earlier start."""
    if not ignored and not ignored_chats:
        return None
    names = ", ".join([f"{n}:" for n in ignored] + list(ignored_chats))
    return (
        f"{config_path} still has {names}. They are ignored: the Watches and chats live in the "
        "database now (imported on an earlier start). Remove them from the file."
    )


def _dry_run(
    config: WatcherConfig, sources: list[Source], transport: httpx.BaseTransport | None
) -> int:
    if config.bot_token:  # first thing: before any other request or file
        with httpx.Client(timeout=30.0, follow_redirects=True, transport=transport) as http:
            check_telegram(
                config.bot_token, [u for s in sources for u in s.chat_uses()], http, time.sleep
            )
    else:
        log.warning("TELEGRAM_BOT_TOKEN is not set: Telegram setup not checked (dry run)")
    for source in sources:
        source.dry_run(sleep=time.sleep, out=print)
    return 0
