"""One poll cycle: read `/alles` (paging down after downtime) and `/hot`, match every Thread
seen against every Watch, post."""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx
from tgpost import AdminWarner, PostSender, TelegramError

from .client import ALLES_URL, HOT_URL, FetchError, MdClient, alles_page_url, thread_page_url
from .config import Config, Watch
from .detect import Verdict, classify, classify_thread_page
from .matcher import match_rule_passes, passes_list_rules
from .models import Thread
from .posting import build_post, post_key
from .store import Store

log = logging.getLogger(__name__)

# Group names in a Watch are only checked against the site's once this many Threads were seen,
# so a fresh install does not warn about names it just has not met yet.
GROUP_CHECK_MIN_THREADS = 200

# Back-off after a block: this Source's own policy (Kleinanzeigen has its own, per search).
# How many `/alles` pages one cycle reads at most while looking for a Thread it already knows.
MAX_PAGES = 5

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
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
) -> CycleReport:
    """Read `/alles` page 1 and post every Thread that matches a Watch and was not posted for it
    yet (one Post per Watch) with the full description as the Post's body. A Watch that has never run records the
    current Threads silently, unless it has `backfill`. A dry run prints the matches instead and
    touches neither Telegram nor `store`'s state (pass an in-memory store). Never raises for a failed fetch or a failed send; both go
    to the report and are retried next cycle.

    When page 1 holds no Thread that is already stored (downtime), further `/alles` pages are read
    until one does, at most `MAX_PAGES` (reaching the limit logs a warning); nothing is paged on
    an empty store, where there is nothing to catch up. `/hot` page 1 is read every cycle too.
    Every Thread seen on any of these pages is stored with its fresh list data and judged again
    for every Watch that has not made a final decision about it (posted, recorded silently, or
    turned it down on `match`), so a Thread that gets hot later is posted then. Oldest first.
    Each extra page is requested after a polite 2-5 s pause and stops further paging when it
    fails; a block on one of them backs off like a block on page 1 (what was read is still
    handled, without Thread page requests), any other failure on `/hot` is only reported.

    A block (HTTP 403/429, a challenge page) sets `report.retry_after` (exponential back-off,
    counted in `state`) and a page that loads but yields no Threads is a layout change; both warn
    the admin chat (`config.admin_chat_id`), each kind at most hourly (`state` keeps the times).

    The description (and with it the `match` rule and the Post body) comes from the Thread page.
    It is fetched only for a Thread that passes every other rule of some Watch that is not
    seeding silently, once per Thread per cycle whatever the number of Watches, `sleep`ing 2-5 s
    before each request. If that fetch fails the Thread is not recorded for the Watch, so it is
    retried next cycle, never posted without its description: a block (HTTP 403/429, challenge
    page) stops all further Thread page requests of the cycle and backs off like a list-page block
    (`report.retry_after`, admin warning); a Thread page that loads without a description is a
    layout change (admin warning, hourly); any other failure is only reported."""
    state = state if state is not None else MdState()
    warner = AdminWarner(poster, config.admin_chat_id, clock, state.last_warning,
                         dry_run=dry_run, out=out)
    client = MdClient(http, sleep, rng)
    report = CycleReport()
    try:
        page = client.get_page(ALLES_URL)
    except FetchError as exc:
        _report_error(report, str(exc))
        return report
    check = classify(page.status, page.text)
    if check.verdict is Verdict.BLOCKED:
        return _blocked(report, state, warner, f"{check.reason} from {ALLES_URL}")
    if check.verdict is Verdict.ERROR:
        _report_error(report, f"{check.reason} from {ALLES_URL}")
        return report
    failures_before, state.failures = state.failures, 0
    threads = list(check.threads)
    if check.verdict is Verdict.LAYOUT:
        report.layout_changed = True
        report.errors.append("layout change: page without Threads")
        log.warning("mydealz: /alles yielded no Threads")
        warner.warn(
            "layout",
            "mydealz: /alles loaded but yielded no Threads. The site layout probably changed.",
        )
        return report
    blocked = False
    batches = [threads]  # newest page first
    if store.thread_count() and not any(store.knows_thread(t.thread_id) for t in threads):
        more, blocked = _page_down(client, store, report, state, warner, threads)
        batches += more
    hot, hot_blocked = (None, True) if blocked else _read_hot(client, report, state, warner)
    blocked = blocked or hot_blocked
    ordered: list[Thread] = []  # oldest first, so a chat reads chronologically
    seen_ids: set[str] = set()
    for t in [t for batch in reversed(batches) for t in reversed(batch)] + list(hot or ()):
        if t.thread_id not in seen_ids:
            seen_ids.add(t.thread_id)
            ordered.append(t)
    report.seen = len(ordered)
    quiet = {w.name for w in config.watches if not dry_run and not w.backfill
             and not store.is_seeded(w.name)}
    pages = _ThreadPages(client, report, state, warner, failures_before, blocked)
    for thread in ordered:
        store.save_thread(thread)
        for watch in config.watches:
            if store.handled(watch.name, thread.thread_id):
                continue
            _decide(watch, thread, store, poster, watch.name in quiet, dry_run, out, report,
                    pages)
    for watch in config.watches:
        store.mark_seeded(watch.name)
    if not dry_run:
        _warn_unknown_groups(config, store)
    log.info(report.line())
    return report


def _page_down(
    client: MdClient, store: Store, report: CycleReport, state: MdState, warner: AdminWarner,
    first: list[Thread],
) -> tuple[list[list[Thread]], bool]:
    """Pages 2.. of `/alles` until one holds a stored Thread (at most `MAX_PAGES` pages in all).
    Returns the Threads of those pages and whether a block was seen."""
    batches: list[list[Thread]] = []
    for number in range(2, MAX_PAGES + 1):
        url = alles_page_url(number)
        try:
            page = client.get_list_page(url)
        except FetchError as exc:
            _report_error(report, str(exc))
            return batches, False
        check = classify(page.status, page.text)
        if check.verdict is Verdict.BLOCKED:
            _blocked(report, state, warner, f"{check.reason} from {url}")
            return batches, True
        if check.verdict is not Verdict.OK:
            _report_error(report, f"{check.reason or check.verdict} from {url}")
            return batches, False
        batches.append(list(check.threads))
        if any(store.knows_thread(t.thread_id) for t in check.threads):
            return batches, False
    log.warning("mydealz: no known Thread on the first %d pages of /alles; Threads older than "
                "page %d were missed (downtime longer than the paging limit)", MAX_PAGES,
                MAX_PAGES)
    return batches, False


def _read_hot(
    client: MdClient, report: CycleReport, state: MdState, warner: AdminWarner,
) -> tuple[list[Thread] | None, bool]:
    """`/hot` page 1: its Threads (None when it could not be read) and whether it was a block."""
    try:
        page = client.get_list_page(HOT_URL)
    except FetchError as exc:
        _report_error(report, str(exc))
        return None, False
    check = classify(page.status, page.text)
    if check.verdict is Verdict.BLOCKED:
        _blocked(report, state, warner, f"{check.reason} from {HOT_URL}")
        return None, True
    if check.verdict is not Verdict.OK:
        _report_error(report, f"{check.reason or check.verdict} from {HOT_URL}")
        return None, False
    return list(check.threads), False


def _report_error(report: CycleReport, message: str) -> None:
    """Record a failure in the report and the log; the cycle goes on."""
    report.errors.append(message)
    log.warning("mydealz: %s", message)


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


class _ThreadPages:
    """The descriptions of this cycle: one Thread page request per Thread however many Watches
    ask, none once a block was seen."""

    def __init__(
        self, client: MdClient, report: CycleReport, state: MdState, warner: AdminWarner,
        failures_before: int, blocked: bool = False,
    ) -> None:
        self._client, self._report, self._state, self._warner = client, report, state, warner
        self._failures_before = failures_before
        self._cache: dict[str, str | None] = {}
        self._blocked = blocked  # a list page was blocked already: no further requests

    def description(self, thread: Thread) -> str | None:
        """The full description as plain text, or None when it could not be had this cycle."""
        if thread.thread_id in self._cache:
            return self._cache[thread.thread_id]
        if self._blocked:
            return None
        result = self._fetch(thread)
        self._cache[thread.thread_id] = result
        return result

    def _fetch(self, thread: Thread) -> str | None:
        url = thread_page_url(thread.thread_id)
        try:
            page = self._client.get_thread_page(thread.thread_id)
        except FetchError as exc:
            _report_error(self._report, str(exc))
            return None
        check = classify_thread_page(page.status, page.text)
        match check.verdict:
            case Verdict.OK:
                return check.description
            case Verdict.BLOCKED:
                self._blocked = True
                self._state.failures = self._failures_before  # one more block, not a fresh start
                _blocked(self._report, self._state, self._warner, f"{check.reason} from {url}")
            case Verdict.LAYOUT:
                _report_error(self._report, f"layout change: {check.reason} at {url}")
                self._warner.warn(
                    "thread-layout",
                    f"mydealz: a Thread page loaded without its description ({url}). The site "
                    "layout probably changed; Threads that need the description are not posted.",
                )
            case _:
                _report_error(self._report, f"{check.reason} from {url}")
        return None


def _decide(
    watch: Watch, thread: Thread, store: Store, poster: PostSender | None, quiet: bool,
    dry_run: bool, out: Callable[[str], None], report: CycleReport, pages: _ThreadPages,
) -> None:
    """Handle one (Thread, Watch). A failed send or Thread page fetch is not recorded, so it is
    retried next cycle. A Watch that seeds silently never fetches: it records whether the Thread
    passed the rules that need no description."""
    list_rules_pass = passes_list_rules(watch, thread)
    if not list_rules_pass or quiet:
        # a Thread failing a list rule is judged again when seen with other data later
        store.record(watch.name, thread.thread_id, matched=list_rules_pass, notified=False)
        return
    description = pages.description(thread)
    if description is None:
        return
    if not match_rule_passes(watch, thread, description):
        # final: it passed the list rules, so only the description (not re-read) turned it down
        store.record(watch.name, thread.thread_id, matched=True, notified=False)
        return
    report.matches += 1
    if dry_run:
        _print_match(watch, thread, out)
        return
    assert poster is not None
    try:
        poster.send_post(
            watch.chat_id, post_key(watch.name, thread.thread_id), build_post(thread, description)
        )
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
