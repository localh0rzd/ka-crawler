"""One poll cycle: read `/alles` page 1, match every new Thread against every Watch, post."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx
from tgpost import AdminWarner, PostSender, TelegramError

from .client import ALLES_URL, FetchError, MdClient
from .config import Config, Watch
from .detect import Verdict, classify
from .matcher import matches
from .models import Thread
from .posting import build_post, post_key
from .store import Store

log = logging.getLogger(__name__)

# Group names in a Watch are only checked against the site's once this many Threads were seen,
# so a fresh install does not warn about names it just has not met yet.
GROUP_CHECK_MIN_THREADS = 200

# Back-off after a block: this Source's own policy (Kleinanzeigen has its own, per search).
BACKOFF_BASE = 300.0
BACKOFF_MAX = 6 * 3600.0


def backoff_delay(failures: int) -> float:
    """Seconds to stay away after `failures` consecutive blocks: 5 min, doubling, up to 6 h."""
    return float(min(BACKOFF_BASE * 2 ** (failures - 1), BACKOFF_MAX))


@dataclass
class MdState:
    """What a long-running Source keeps across cycles: the block back-off and when each kind of
    admin warning was last sent."""

    failures: int = 0  # consecutive blocked cycles
    last_warning: dict[str, float] = field(default_factory=dict)


@dataclass
class CycleReport:
    seen: int = 0
    matches: int = 0
    posted: int = 0
    errors: list[str] = field(default_factory=list)
    layout_changed: bool = False
    retry_after: float | None = None  # set by a block: seconds to wait before the next poll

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
    state: MdState | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> CycleReport:
    """Read `/alles` page 1 and post every new Thread that matches a Watch (one Post per
    Watch). A Watch that has never run records the current Threads silently, unless it has
    `backfill`. A dry run prints the matches instead and touches neither Telegram nor `store`'s
    state (pass an in-memory store). Never raises for a failed fetch or a failed send; both go
    to the report and are retried next cycle.

    A block (HTTP 403/429, a challenge page) sets `report.retry_after` (exponential back-off,
    counted in `state`) and a page that loads but yields no Threads is a layout change; both warn
    the admin chat (`config.admin_chat_id`), each kind at most hourly (`state` keeps the times)."""
    state = state if state is not None else MdState()
    warner = AdminWarner(poster, config.admin_chat_id, clock, state.last_warning,
                         dry_run=dry_run, out=out)
    client = MdClient(http)
    report = CycleReport()
    try:
        page = client.get_page(ALLES_URL)
    except FetchError as exc:
        report.errors.append(str(exc))
        log.warning("mydealz: %s", exc)
        return report
    check = classify(page.status, page.text)
    if check.verdict is Verdict.BLOCKED:
        return _blocked(report, state, warner, f"{check.reason} from {ALLES_URL}")
    if check.verdict is Verdict.ERROR:
        report.errors.append(f"{check.reason} from {ALLES_URL}")
        log.warning("mydealz: %s from %s", check.reason, ALLES_URL)
        return report
    state.failures = 0
    threads = list(check.threads)
    report.seen = len(threads)
    if check.verdict is Verdict.LAYOUT:
        report.layout_changed = True
        report.errors.append("layout change: page without Threads")
        log.warning("mydealz: /alles yielded no Threads")
        warner.warn(
            "layout",
            "mydealz: /alles loaded but yielded no Threads. The site layout probably changed.",
        )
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


def _blocked(report: CycleReport, state: MdState, warner: AdminWarner, why: str) -> CycleReport:
    state.failures += 1
    report.retry_after = backoff_delay(state.failures)
    report.errors.append(f"blocked: {why}")
    log.warning("mydealz blocked (%s); backing off %.0fs", why, report.retry_after)
    warner.warn("blocked", f"mydealz: the site appears to block requests ({why}). Backing off.")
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
