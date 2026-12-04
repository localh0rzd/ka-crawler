"""Command line entry point: `watcher`."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

import httpx
from tgpost import ChatLookupError, TelegramConfigError, check_telegram
from watchconfig import ConfigError

from .config import WatcherConfig, load_config
from .kleinanzeigen import KleinanzeigenSource
from .logsetup import setup_logging
from .mydealz import MydealzSource
from .orchestrator import Orchestrator
from .source import Source

log = logging.getLogger(__name__)


def build_sources(
    config: WatcherConfig, transport: httpx.BaseTransport | None
) -> list[Source]:
    sources: list[Source] = []
    if config.kleinanzeigen is not None:
        sources.append(KleinanzeigenSource(config.kleinanzeigen, transport=transport))
    if config.mydealz is not None:
        sources.append(MydealzSource(config.mydealz, transport=transport))
    return sources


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
             "sent, no state written; the Telegram setup is checked only if "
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
        sources = build_sources(config, transport)
        if args.source is not None:
            names = [s.name for s in sources]
            if args.source not in names:
                raise ConfigError(
                    f"--source {args.source}: not a configured Source "
                    f"(configured: {', '.join(names)})"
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
