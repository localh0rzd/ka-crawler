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

from .logsetup import setup_logging
from .orchestrator import Orchestrator
from .settings import (
    Settings, SourceConfigs, load_sources, parse_source, read_settings, with_stored_chats,
)
from .source import Source
from .sources import SOURCES

log = logging.getLogger(__name__)


def _make_source(
    settings: Settings, name: str, parsed: Any, transport: httpx.BaseTransport | None,
    db_path: Path | None = None,
) -> Source:
    def parse(section: Mapping[str, Any]) -> Any:
        # with a database, the chats are read from it each time: a claim moves the Admin chat
        # while the process runs, and a reload must see it
        now = with_stored_chats(settings, db_path) if db_path is not None else settings
        return parse_source(now, name, section)

    return SOURCES[name].build(parsed, transport, parse)


def source_builder(
    settings: Settings, transport: httpx.BaseTransport | None, db_path: Path | None = None,
) -> Callable[[str, Mapping[str, Any]], Source]:
    """Builds a Source from its section (of the database, or typed in the Admin chat). Raises
    `ConfigError` for an invalid section. With `db_path`, the chats are those the database has
    when the Source is built or reloaded."""
    def build(name: str, section: Mapping[str, Any]) -> Source:
        now = with_stored_chats(settings, db_path) if db_path is not None else settings
        return _make_source(now, name, parse_source(now, name, section), transport, db_path)

    return build


def build_sources(
    settings: Settings, configs: SourceConfigs, transport: httpx.BaseTransport | None
) -> list[Source]:
    return [
        _make_source(settings, name, parsed, transport) for name in SOURCES
        if (parsed := getattr(configs, name)) is not None
    ]


def main(
    argv: list[str] | None = None, *, transport: httpx.BaseTransport | None = None
) -> int:
    parser = argparse.ArgumentParser(prog="watcher", description=__doc__)
    parser.add_argument(
        "--db", type=Path,
        default=Path(os.environ.get("WATCHER_DB", "watcher.db")),
        help="SQLite state file (env WATCHER_DB, default watcher.db)",
    )
    parser.add_argument(
        "--once", action="store_true",
        help="dry run: one cycle of every Source (or of --source), print matches, nothing "
             "sent, no state written; the Watches are read from --db (the database is only "
             "read); the Telegram setup is checked only if TELEGRAM_BOT_TOKEN is set",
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
        # the database is only read here: the state file must not exist before the Telegram
        # check passes (the Orchestrator creates it afterwards)
        settings = read_settings(os.environ, args.db, require_token=not args.once)
        configs = load_sources(settings, args.db)
        sources = build_sources(settings, configs, transport)
        if args.once and not sources:
            raise ConfigError(
                f"no Watches in {args.db}: add them from the Admin chat (/add, /import or the "
                "menu) first; a dry run only reads the database"
            )
        if args.source is not None:
            names = [s.name for s in sources]
            if args.source not in names:
                raise ConfigError(
                    f"--source {args.source}: not a configured Source "
                    f"(configured: {', '.join(names) or 'none'})"
                )
            sources = [s for s in sources if s.name == args.source]
        if args.once:
            return _dry_run(settings, sources, transport)
        assert settings.bot_token is not None
        # SIGTERM/SIGINT only set a flag; the loops stop between listings, never mid-send.
        stop = threading.Event()
        old = {sig: signal.signal(sig, lambda *_: stop.set())
               for sig in (signal.SIGTERM, signal.SIGINT)}
        try:
            with httpx.Client(timeout=30.0, follow_redirects=True, transport=transport) as http:
                Orchestrator(
                    sources, token=settings.bot_token, admin_chat_id=settings.admin_chat_id,
                    db_path=args.db, http=http, stop=stop,
                    source_builder=source_builder(settings, transport, args.db),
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


def _dry_run(
    settings: Settings, sources: list[Source], transport: httpx.BaseTransport | None
) -> int:
    if settings.bot_token:  # first thing: before any other request or file
        with httpx.Client(timeout=30.0, follow_redirects=True, transport=transport) as http:
            check_telegram(
                settings.bot_token, [u for s in sources for u in s.chat_uses()], http, time.sleep
            )
    else:
        log.warning("TELEGRAM_BOT_TOKEN is not set: Telegram setup not checked (dry run)")
    for source in sources:
        source.dry_run(sleep=time.sleep, out=print)
    return 0
