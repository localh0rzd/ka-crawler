"""Command line entry point."""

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

from .categories import resolve_categories
from .client import KaClient
from .config import ConfigError, load_config
from .cycle import run_cycle
from .location import resolve_locations
from .logsetup import setup_logging
from .posting import chat_uses
from .runner import run_forever
from .store import Store

log = logging.getLogger(__name__)


def main(
    argv: list[str] | None = None, *, transport: httpx.BaseTransport | None = None
) -> int:
    parser = argparse.ArgumentParser(prog="ka-crawler", description=__doc__)
    parser.add_argument(
        "-c", "--config", type=Path,
        default=Path(os.environ.get("KA_CRAWLER_CONFIG", "config.yaml")),
        help="config file (env KA_CRAWLER_CONFIG, default config.yaml)",
    )
    parser.add_argument(
        "--db", type=Path,
        default=Path(os.environ.get("KA_CRAWLER_DB", "ka-crawler.db")),
        help="SQLite state file (env KA_CRAWLER_DB, default ka-crawler.db)",
    )
    parser.add_argument(
        "--once", action="store_true",
        help="dry run: one cycle, print matches, nothing sent, no state written; the Telegram "
             "setup is checked only if TELEGRAM_BOT_TOKEN is set",
    )
    args = parser.parse_args(argv)
    setup_logging()
    try:
        config = load_config(args.config, os.environ, require_token=not args.once)
        with httpx.Client(timeout=30.0, follow_redirects=True, transport=transport) as client:
            if config.bot_token:  # first thing: before any other request or file
                check_telegram(config.bot_token, chat_uses(config), client, time.sleep)
            else:  # only possible with --once
                log.warning("TELEGRAM_BOT_TOKEN is not set: Telegram setup not checked (dry run)")
            if args.once:
                ka = KaClient(client, time.sleep)  # one politeness state for the whole run
                config = resolve_categories(resolve_locations(config, ka), ka)
                run_cycle(config, Store(":memory:"), client, clock=time.monotonic,
                          sleep=time.sleep, dry_run=True, ka=ka)
                return 0
            # SIGTERM/SIGINT only set a flag; the loop stops between listings, never mid-send.
            stop = threading.Event()

            def sleep(seconds: float) -> None:
                stop.wait(seconds)  # wakes early on stop

            ka = KaClient(client, sleep)
            config = resolve_categories(resolve_locations(config, ka), ka)
            old = {sig: signal.signal(sig, lambda *_: stop.set())
                   for sig in (signal.SIGTERM, signal.SIGINT)}
            store = Store(args.db)
            try:
                run_forever(config, store, client, sleep=sleep,
                            should_stop=stop.is_set, ka=ka)
            finally:
                store.close()
                for sig, handler in old.items():
                    signal.signal(sig, handler)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    except (ChatLookupError, TelegramConfigError) as exc:
        print(f"startup error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
