"""One poll cycle: read `/alles` page 1, match every new Thread against every Watch, post."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx
from tgpost import PostSender, TelegramError

from .client import ALLES_URL, FetchError, MdClient
from .config import Config, Watch
from .matcher import matches
from .models import Thread
from .parser import parse_threads
from .posting import build_post, post_key
from .store import Store

log = logging.getLogger(__name__)

# Group names in a Watch are only checked against the site's once this many Threads were seen,
# so a fresh install does not warn about names it just has not met yet.
GROUP_CHECK_MIN_THREADS = 200


@dataclass
class CycleReport:
    seen: int = 0
    matches: int = 0
    posted: int = 0
    errors: list[str] = field(default_factory=list)

    def line(self) -> str:
        return (f"source=mydealz seen={self.seen} matches={self.matches} "
                f"posted={self.posted} errors={len(self.errors)}")


def run_cycle(
    config: Config,
    store: Store,
    http: httpx.Client,
    *,
    poster: PostSender | None,
    dry_run: bool = False,
    out: Callable[[str], None] = print,
) -> CycleReport:
    """Read `/alles` page 1 and post every new Thread that matches a Watch (one Post per
    Watch). A Watch that has never run records the current Threads silently, unless it has
    `backfill`. A dry run prints the matches instead and touches neither Telegram nor `store`'s
    state (pass an in-memory store). Never raises for a failed fetch or a failed send; both go
    to the report and are retried next cycle."""
    client = MdClient(http)
    report = CycleReport()
    try:
        threads = parse_threads(client.get_page(ALLES_URL))
    except FetchError as exc:
        report.errors.append(str(exc))
        log.warning("mydealz: %s", exc)
        return report
    report.seen = len(threads)
    if not threads:
        report.errors.append("page without Threads")
        log.warning("mydealz: /alles yielded no Threads")
        return report
    quiet = {w.name for w in config.watches if not dry_run and not w.backfill
             and not store.is_seeded(w.name)}
    for thread in reversed(threads):  # oldest first, so a chat reads chronologically
        store.save_thread(thread)
        for watch in config.watches:
            if store.handled(watch.name, thread.thread_id):
                continue
            _decide(watch, thread, store, poster, watch.name in quiet, dry_run, out, report)
    for watch in config.watches:
        store.mark_seeded(watch.name)
    if not dry_run:
        _warn_unknown_groups(config, store)
    log.info(report.line())
    return report


def _warn_unknown_groups(config: Config, store: Store) -> None:
    """Warn once per (Watch, name) per process about a configured group name that no stored
    Thread has had (most likely a typo)."""
    configured = [(w.name, name) for w in config.watches
                  for name in (*w.groups.include, *w.groups.exclude)
                  if (w.name, name) not in store.warned_groups]
    if not configured or store.thread_count() < GROUP_CHECK_MIN_THREADS:
        return
    seen = store.seen_group_names()
    for watch_name, name in configured:
        if name.casefold() not in seen:
            store.warned_groups.add((watch_name, name))
            log.warning("watch %s: group '%s' was not seen on any of the %d Threads read so far; "
                        "check the spelling (group url name, e.g. 'elektronik')",
                        watch_name, name, store.thread_count())


def _decide(
    watch: Watch, thread: Thread, store: Store, poster: PostSender | None, quiet: bool,
    dry_run: bool, out: Callable[[str], None], report: CycleReport,
) -> None:
    """Handle one (Thread, Watch). A failed send is not recorded, so it is retried next cycle."""
    is_match = matches(watch, thread)
    if not is_match or quiet:
        store.record(watch.name, thread.thread_id, matched=is_match, notified=False)
        return
    report.matches += 1
    if dry_run:
        _print_match(watch, thread, out)
        return
    assert poster is not None
    try:
        poster.send_post(watch.chat_id, post_key(watch.name, thread.thread_id), build_post(thread))
    except TelegramError as exc:
        report.errors.append(f"telegram: {exc}")
        log.error("watch %s: sending %s failed: %s", watch.name, thread.thread_id, exc)
        return
    store.record(watch.name, thread.thread_id, matched=True, notified=True)
    report.posted += 1


def _print_match(watch: Watch, thread: Thread, out: Callable[[str], None]) -> None:
    out(f"[{watch.name}] MATCH {thread.title}")
    price = "-" if thread.price is None else f"{thread.price:g} €"
    out(f"  type: {thread.type}  price: {price}  temperature: {thread.temperature:.0f}°  "
        f"merchant: {thread.merchant_name or '-'}  group: {thread.group_name or '-'}")
    out(f"  {thread.link}")
