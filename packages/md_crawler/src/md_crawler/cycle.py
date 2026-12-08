"""One poll cycle: read `/alles` (paging down after downtime) and `/hot`, match every Thread
seen against every Watch, post; and the recheck pass over Hearted Threads."""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace

import httpx
from tgpost import (
    AVAILABLE_AGAIN,
    EXPIRED,
    GONE,
    AdminWarner,
    HeartedCopies,
    PostCurrentProgress,
    PostKey,
    PostSender,
    TelegramError,
    change_notice,
    is_copy_watch,
    match_reason_line,
    plain,
    price_change,
)

from .client import ALLES_URL, HOT_URL, FetchError, MdClient, alles_page_url
from .config import Config, Watch
from .detect import Verdict, classify, classify_thread_page
from .matcher import match_hits, match_rule_passes, passes_list_rules
from .models import Thread, thread_page_url
from .posting import (
    GONE_PREFIX,
    EXPIRED_MARKER,
    NO_PRICE,
    SOURCE,
    SURPLUS_TEXT,
    build_post,
    post_key,
    price_text,
)
from .store import Store

log = logging.getLogger(__name__)

# Group names in a Watch are only checked against the site's once this many Threads were seen,
# so a fresh install does not warn about names it just has not met yet.
GROUP_CHECK_MIN_THREADS = 200

# Back-off after a block: this Source's own policy (Kleinanzeigen has its own, per search).
# How many `/alles` pages one cycle reads at most while looking for a Thread it already knows.
MAX_PAGES = 5

# How many Hearted Threads one recheck pass looks at at most (each after a 2-5 s pause), so a
# long list is spread over cycles instead of making one cycle long.
RECHECK_LIMIT = 3

OVERDUE_WARNING = "recheck-overdue"  # key in `MdState.last_warning`
OVERDUE_WARNING_EVERY = 3600.0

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
    recheck_failures: int = 0  # consecutive blocked re-check passes (a clean poll must not reset it)
    last_warning: dict[str, float] = field(default_factory=dict)
    post_current: set[str] = field(default_factory=set)  # post the current matches that have no Post


@dataclass
class CycleReport:
    seen: int = 0
    matches: int = 0
    posted: int = 0
    errors: list[str] = field(default_factory=list)
    layout_changed: bool = False
    retry_after: float | None = None  # set by a block: seconds to wait before the next poll
    stopped: bool = False  # `should_stop` cut the cycle short: Threads are left unjudged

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
    progress: PostCurrentProgress | None = None,
    should_stop: Callable[[], bool] = lambda: False,
    stop_reason: Callable[[], str] = lambda: "shutting down",
) -> CycleReport:
    """Read `/alles` page 1 and post every Thread that matches a Watch and was not posted for it
    yet (one Post per Watch) with the full description as the Post's body. A Watch that has never run records the
    current Threads silently, unless it has `backfill`. A dry run prints the matches instead and
    touches neither Telegram nor `store`'s state (pass an in-memory store). Never raises for a failed fetch or a failed send; both go
    to the report and are retried next cycle.

    When page 1 holds no Thread that is already stored (downtime), further `/alles` pages are read
    until one does, at most `MAX_PAGES` (reaching the limit logs a warning); nothing is paged on
    an empty store, where there is nothing to catch up. `/hot` page 1 is read too, but only when some Watch has `min_temperature`.
    Every Thread seen on any of these pages is stored with its fresh list data and judged again
    for every Watch that has not made a final decision about it (posted, recorded silently, or
    turned it down on `match`), so a Thread that gets hot later is posted then. Oldest first.
    A Thread the store has never seen that only `/hot` shows is old news: it is recorded
    silently (an unseeded `backfill` Watch excepted), not posted.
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
    layout change (admin warning, hourly); any other failure is only reported.

    `should_stop` is checked before each Thread is judged (never mid-send): it is true at
    shutdown and while a change of the settings waits (`stop_reason` says which). A cycle it cuts
    short (`report.stopped`) leaves the rest of the Threads unjudged and does not mark any Watch
    seeded, so an unfinished first run (a backfill) and a "Post current matches" pass go on at the
    next cycle, which skips what was decided already (nothing is posted twice).

    `progress` hears how the "Post current matches" requests of Watches go (not in a dry run):
    reading, which Thread of how many is judged, and whether the request is done or stays
    pending."""
    state = state if state is not None else MdState()
    passes = _Passes(
        progress, () if dry_run else [w.name for w in config.watches if w.name in state.post_current])
    passes.reading()
    try:
        report = _run_cycle(config, store, http, poster, dry_run, out, state, clock, sleep, rng,
                            passes, should_stop)
    except Exception as exc:
        passes.end(state, None, f"{type(exc).__name__}: {exc}")
        raise
    passes.end(state, report, stop_reason() if report.stopped else None)
    return report


class _Passes:
    """How far the "Post current matches" requests of this cycle are, per Watch, and what the
    `progress` listener is told about them."""

    def __init__(self, progress: PostCurrentProgress | None, watches: Collection[str]) -> None:
        self._progress = progress
        self.watches = frozenset(watches)
        self._posted = dict.fromkeys(watches, 0)
        self._done = 0
        self._total: int | None = None  # None while the pages are still read

    def reading(self) -> None:
        if self._progress is not None:
            for name in self._posted:
                self._progress.reading(name)

    def posted(self, name: str, count: int) -> None:
        if name in self._posted:
            self._posted[name] += count

    def begin(self, total: int) -> None:
        """The pages are read: `total` Threads are to be judged."""
        self._total = total
        self.judged(0)

    def judged(self, done: int) -> None:
        """`done` Threads are judged for every Watch of the passes."""
        self._done = done
        if self._progress is not None and self._total is not None:
            for name, posted in self._posted.items():
                self._progress.checking(name, done, self._total, posted)

    def end(self, state: MdState, report: CycleReport | None, reason: str | None) -> None:
        """The cycle is over: a Watch that is no longer pending is done, the others stay pending."""
        if self._progress is None:
            return
        if reason is None and report is not None and report.errors:
            reason = report.errors[-1]
        for name, posted in self._posted.items():
            if name in state.post_current:
                self._progress.interrupted(name, self._done, self._total, posted, reason)
            else:
                self._progress.finished(name, self._done, posted)


def _run_cycle(
    config: Config, store: Store, http: httpx.Client, poster: PostSender | None, dry_run: bool,
    out: Callable[[str], None], state: MdState, clock: Callable[[], float],
    sleep: Callable[[float], None], rng: random.Random | None, passes: _Passes,
    should_stop: Callable[[], bool],
) -> CycleReport:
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
        state.failures += 1
        return _blocked(report, state.failures, warner, f"{check.reason} from {ALLES_URL}")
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
        more, blocked = _page_down(client, store, report, state, warner, failures_before)
        batches += more
    wants_hot = any(w.min_temperature is not None for w in config.watches)
    if blocked:
        hot, hot_blocked = None, True
    elif wants_hot:
        hot, hot_blocked = _read_hot(client, report, state, warner, failures_before)
    else:
        hot, hot_blocked = None, False
    blocked = blocked or hot_blocked
    ordered: list[Thread] = []  # oldest first, so a chat reads chronologically
    seen_ids: set[str] = set()
    for t in [t for batch in reversed(batches) for t in reversed(batch)] + list(hot or ()):
        if t.thread_id not in seen_ids:
            seen_ids.add(t.thread_id)
            ordered.append(t)
    report.seen = len(ordered)
    quiet = {w.name for w in config.watches if not dry_run and not store.is_seeded(w.name)
             and (not w.backfill or store.is_quiet(w.name))}
    # Threads first seen on `/hot`: older than what `/alles` showed so far (a hot Thread has been
    # around for hours), so they are recorded silently; else the first `/hot` read of a store
    # that predates it would post every hot Thread of the day. Only an unseeded `backfill` Watch
    # wants the current Threads, wherever they came from.
    alles_ids = {t.thread_id for batch in batches for t in batch}
    hot_old = set() if dry_run else {
        t.thread_id for t in hot or ()
        if t.thread_id not in alles_ids and not store.knows_thread(t.thread_id)
    }
    backfilling = {w.name for w in config.watches
                   if w.backfill and w.name not in quiet and not store.is_seeded(w.name)}
    pages = _ThreadPages(client, report, state, warner, failures_before, store, blocked)
    # "Post current matches": these Watches judge every Thread online that has no Post yet,
    # whatever they decided before, and never record silently
    forced = set(passes.watches)
    passes.begin(len(ordered))
    for number, thread in enumerate(ordered, 1):
        if should_stop():
            report.stopped = True
            break
        store.save_thread(thread)
        for watch in config.watches:
            if watch.name in forced:
                if store.posted(watch.name, thread.thread_id):
                    continue
                posted_before = report.posted
                _decide(watch, thread, store, poster, False, dry_run, out, report, pages)
                passes.posted(watch.name, report.posted - posted_before)
                continue
            if store.handled(watch.name, thread.thread_id):
                continue
            silent = watch.name in quiet or (
                thread.thread_id in hot_old and watch.name not in backfilling)
            _decide(watch, thread, store, poster, silent, dry_run, out, report, pages)
        if report.retry_after is None:  # after a block the Threads are skipped, not judged
            passes.judged(number)
    if not report.stopped:  # a first run that was cut short goes on where it stopped
        for watch in config.watches:
            store.mark_seeded(watch.name)
    if forced and not report.stopped and report.retry_after is None and report.seen > 0 and not any(
        e.startswith("telegram:") for e in report.errors
    ):
        state.post_current -= forced  # done; after a block or a failed send it stays pending
    if not dry_run:
        _warn_unknown_groups(config, store)
    log.info(report.line())
    return report


def _page_down(
    client: MdClient, store: Store, report: CycleReport, state: MdState, warner: AdminWarner,
    failures_before: int,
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
            state.failures = failures_before + 1  # one more block, not a fresh start
            _blocked(report, state.failures, warner, f"{check.reason} from {url}")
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
    failures_before: int,
) -> tuple[list[Thread] | None, bool]:
    """`/hot` page 1: its Threads (None when it could not be read) and whether it was a block."""
    try:
        page = client.get_list_page(HOT_URL)
    except FetchError as exc:
        _report_error(report, str(exc))
        return None, False
    check = classify(page.status, page.text)
    if check.verdict is Verdict.BLOCKED:
        state.failures = failures_before + 1
        _blocked(report, state.failures, warner, f"{check.reason} from {HOT_URL}")
        return None, True
    if check.verdict is not Verdict.OK:
        _report_error(report, f"{check.reason or check.verdict} from {HOT_URL}")
        return None, False
    return list(check.threads), False


def _report_error(report: CycleReport | RecheckReport, message: str) -> None:
    """Record a failure in the report and the log; the cycle goes on."""
    report.errors.append(message)
    log.warning("mydealz: %s", message)


def _blocked[R: (CycleReport, RecheckReport)](
    report: R, failures: int, warner: AdminWarner, why: str
) -> R:
    """One more block, the `failures`-th in a row: back off for that long and warn."""
    report.retry_after = backoff_delay(failures)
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


def _resolve_links(
    text: str, links: Sequence[str], store: Store, client: MdClient, *, request: bool = True,
) -> str:
    """`text` with each link target of `links` replaced by where it finally leads: the stored
    resolution, else (when `request` is true) one request to find it out, which is then stored.
    A target that cannot be resolved (a failed request, a block, `request` false) stays as it is,
    a working link, and is not stored, so it is tried again later. A failure never counts as the
    site blocking us; a block of a Thread page is its own check."""
    for target in sorted(links, key=len, reverse=True):  # a target may be the start of another
        final = store.resolved_link(target)
        if final is None and request:
            try:
                final = client.resolve_link(target)
            except FetchError as exc:
                log.warning("could not resolve the description link %s: %s", target, exc)
                continue
            store.save_link(target, final)
        if final is not None:
            text = text.replace(target, final)
    return text


class _ThreadPages:
    """The descriptions of this cycle: one Thread page request per Thread however many Watches
    ask, none once a block was seen. A description is read with its link targets unresolved (the
    match rule runs on that); `resolved` resolves the links, once per Thread, only for a Thread
    that matched, and makes no link request once a block was seen."""

    def __init__(
        self, client: MdClient, report: CycleReport, state: MdState, warner: AdminWarner,
        failures_before: int, store: Store, blocked: bool = False,
    ) -> None:
        self._client, self._report, self._state, self._warner = client, report, state, warner
        self._store = store
        self._failures_before = failures_before
        self._cache: dict[str, tuple[str, tuple[str, ...]] | None] = {}
        self._resolved: dict[str, str] = {}
        self._blocked = blocked  # a list page was blocked already: no further requests

    def description(self, thread: Thread) -> str | None:
        """The full description as plain text, its links not resolved yet, or None when it could
        not be had this cycle."""
        found = self._page(thread)
        return None if found is None else found[0]

    def resolved(self, thread: Thread) -> str:
        """The description of a matching Thread with each link target replaced by where it
        finally leads (see `_resolve_links`); resolved once however many Watches match. Once a
        block was seen only stored resolutions are applied, no request is made."""
        if thread.thread_id in self._resolved:
            return self._resolved[thread.thread_id]
        found = self._page(thread)
        assert found is not None, "resolved() is for a Thread whose description was read"
        text, links = found
        result = _resolve_links(text, links, self._store, self._client, request=not self._blocked)
        if not self._blocked:  # a partial resolution is not kept: a later Watch may do better
            self._resolved[thread.thread_id] = result
        return result

    def _page(self, thread: Thread) -> tuple[str, tuple[str, ...]] | None:
        if thread.thread_id in self._cache:
            return self._cache[thread.thread_id]
        if self._blocked:
            return None
        result = self._fetch(thread)
        self._cache[thread.thread_id] = result
        return result

    def _fetch(self, thread: Thread) -> tuple[str, tuple[str, ...]] | None:
        url = thread_page_url(thread.thread_id, thread.title_slug)
        try:
            page = self._client.get_thread_page(thread.thread_id, thread.title_slug)
        except FetchError as exc:
            _report_error(self._report, str(exc))
            return None
        check = classify_thread_page(page.status, page.text)
        match check.verdict:
            case Verdict.OK:
                return check.description, tuple(check.links)
            case Verdict.BLOCKED:
                self._blocked = True
                self._state.failures = self._failures_before + 1  # not a fresh start
                _blocked(self._report, self._state.failures, self._warner,
                         f"{check.reason} from {url}")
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
    passed the rules that need no description. The match rule runs on the description as read;
    its links are resolved (one request each) only for a Thread that is posted (a dry run prints
    no description, so it resolves nothing)."""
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
    hits = match_hits(watch, thread, description)
    if dry_run:
        _print_match(watch, thread, out, hits)
        return
    assert poster is not None
    try:
        poster.send_post(
            watch.chat_id, post_key(watch.name, thread.thread_id),
            build_post(thread, pages.resolved(thread), hits),
        )
    except TelegramError as exc:
        report.errors.append(f"telegram: {exc}")
        log.error("watch %s: sending %s failed: %s", watch.name, thread.thread_id, exc)
        return
    store.record(watch.name, thread.thread_id, matched=True, notified=True)
    report.posted += 1


def _print_match(
    watch: Watch, thread: Thread, out: Callable[[str], None], hits: Sequence[str] = ()
) -> None:
    out(f"[{watch.name}] MATCH {thread.title}")
    price = "-" if thread.price is None else f"{thread.price:g} €"
    out(f"  type: {thread.type}  price: {price}  temperature: {thread.temperature:.0f}°  "
        f"merchant: {thread.merchant_name or '-'}  group: {thread.group_name or '-'}")
    out(f"  {thread.link}")
    if hits:
        out(f"  {plain(match_reason_line(hits))}")


@dataclass
class RecheckReport:
    checked: int = 0  # Thread pages read
    errors: list[str] = field(default_factory=list)
    retry_after: float | None = None  # set by a block: seconds to stay away

    def line(self) -> str:
        return f"source=mydealz rechecked={self.checked} errors={len(self.errors)}"


def run_recheck(
    config: Config,
    store: Store,
    http: httpx.Client,
    *,
    poster: PostSender | None,
    now: Callable[[], float] = time.time,
    state: MdState | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
    should_stop: Callable[[], bool] = lambda: False,
    hearted_chat: Callable[[], int | None] = lambda: None,
) -> RecheckReport:
    """Re-check the Hearted Threads that are due and bring their Posts up to date.

    Hearted belongs to the Thread, not to one Watch's Post: a Thread is read from its Thread
    page once per `config.recheck_interval` however many Watches posted it (`now` is the wall
    clock; the schedule is in `store`), at most `RECHECK_LIMIT` per call, the longest waiting
    first, each after a polite 2-5 s pause, and then every Post of it is edited in place when
    title, price, temperature, voucher code, image or description changed (what is unchanged
    costs no Telegram call). A Post is never deleted for no longer matching its Watch.

    - Expired: the caption starts with `EXPIRED_MARKER` and a Change notice tells it; it is
      still re-checked, until it has been Expired for `config.expired_watch_days`: then it
      counts as gone (the marker stays, a Change notice tells it, the Post is no longer tracked
      and the Thread no longer re-checked).
    - Active again: the marker goes and a Change notice tells it.
    - Price changed (either direction): a Change notice tells it. Temperature, title, voucher
      code, image and description changes are only edited in.
    - Deleted (HTTP 410): the caption starts with `GONE_PREFIX`, a Change notice tells it, the
      Post is no longer tracked and the Thread no longer re-checked.

    One Change notice per re-check of a Thread lists every change that matters; it replies to
    the first of the Thread's Posts. What the Posts last showed (price, Expired since) is kept
    in the state file, so the first re-check after a restart tells nothing it told before.

    A block stops the pass, backs off (`report.retry_after`) and warns the admin chat like a
    block on a list page; the Thread stays due. A Hearted Thread is followed whatever happens to
    its Watches: the Posts of a paused or removed Watch are edited too (in the chat of their
    Message map). Any other failure (fetch, Telegram, a Thread
    page that does not read) is reported and the Thread waits for its next interval, so one
    broken Thread never starves the rest. `should_stop` is checked before each Thread. Never
    raises for those.

    With a Hearted chat (`hearted_chat()`, read at the start of the pass) the Thread's Hearted
    copy is sent (and brought up to date) there first: from then on only the copy is edited, the
    Change notice replies to it (in the channel) and a Thread that is gone marks it. The Posts of
    the Watches get no edit once a copy exists."""
    report = RecheckReport()
    if poster is None:
        return report
    state = state if state is not None else MdState()
    warner = AdminWarner(poster, config.admin_chat_id, clock, state.last_warning)
    client = MdClient(http, sleep, rng)
    chat = hearted_chat()
    copies = HeartedCopies(store.posts, poster, SOURCE) if chat is not None else None
    if copies is not None and chat is not None:
        copies.end_stopped(chat)  # following stopped (💩, un-hearted): the copies go
    start = now()
    for thread_id, _ in store.long_expired(start - config.expired_watch_days * 86400.0):
        if should_stop():
            break
        posts = store.posts.posts_of_item(SOURCE, thread_id)
        _recheck_gone(config, store, poster, posts, thread_id, report, now(), expired=True,
                      copies=copies, hearted_chat=chat)
    _warn_overdue(store, state, clock(), start, config.recheck_interval)
    due = store.due_rechecks(start, config.recheck_interval, RECHECK_LIMIT)
    if copies is not None and chat is not None:
        # a Thread whose Hearted copy is still to be sent (the Hearted chat was set or changed
        # while it was Hearted, or the copy was begun before a restart) is read now, whatever
        # its schedule: the whole backlog in one pass, each Thread paced like any other
        listed = {thread_id for thread_id, _ in due}
        due += [(thread_id, since) for thread_id, since in store.followed_threads()
                if thread_id not in listed and copies.pending(thread_id, chat)]
    for thread_id, expired_since in due:
        if should_stop():
            break
        posts = store.posts.posts_of_item(SOURCE, thread_id)
        if not posts and not (  # nothing of it is in the Message map, and no copy to keep up
                copies is not None and chat is not None and copies.exists(thread_id, chat)):
            store.mark_checked(thread_id, now())
            continue
        slug = store.stored_slug(thread_id)
        url = thread_page_url(thread_id, slug)
        try:
            page = client.get_thread_page(thread_id, slug)
        except FetchError as exc:
            _report_error(report, str(exc))
            store.mark_checked(thread_id, now())
            continue
        check = classify_thread_page(page.status, page.text)
        if check.verdict is not Verdict.BLOCKED:
            report.checked += 1
        if check.verdict is Verdict.BLOCKED:
            state.recheck_failures += 1
            _blocked(report, state.recheck_failures, warner, f"{check.reason} from {url}")
            break
        state.recheck_failures = 0
        if check.verdict is Verdict.GONE:
            _recheck_gone(config, store, poster, posts, thread_id, report, now(),
                          copies=copies, hearted_chat=chat)
            continue
        if check.verdict is Verdict.OK and check.thread is not None:
            description = _resolve_links(check.description, check.links, store, client)
            _recheck_update(_chats_of(config, store, posts), store, poster,
                            posts, check.thread, description, expired_since, report, now(),
                            watches={w.name: w for w in config.watches},
                            copies=copies, hearted_chat=chat)
            continue
        if check.verdict is Verdict.OK or check.verdict is Verdict.LAYOUT:
            _report_error(report, f"layout change: Thread page without Thread data at {url}")
            warner.warn(
                "thread-layout",
                f"mydealz: a Thread page loaded without its Thread data ({url}). The site "
                "layout probably changed; Hearted Threads are not updated.",
            )
        else:
            _report_error(report, f"{check.reason} from {url}")
        store.mark_checked(thread_id, now())
    log.info(report.line())
    return report


def _warn_overdue(
    store: Store, state: MdState, clock_now: float, now: float, interval: float,
) -> None:
    """Log (at most hourly) that Hearted Threads wait longer than one `interval` beyond their
    due time: more of them than `RECHECK_LIMIT` per cycle can serve."""
    overdue = store.overdue_rechecks(now, interval)
    last = state.last_warning.get(OVERDUE_WARNING)
    if not overdue or (last is not None and clock_now - last < OVERDUE_WARNING_EVERY):
        return
    state.last_warning[OVERDUE_WARNING] = clock_now
    log.warning("mydealz: %d Hearted Threads are overdue for their re-check by more than one "
                "recheck_interval (%.0f s); there are more of them than the %d re-checks per "
                "cycle can serve", overdue, interval, RECHECK_LIMIT)


def _chats_of(config: Config, store: Store, posts: Sequence[PostKey]) -> dict[str, int | str]:
    """The chat each Post is edited in: its Watch's configured chat, or (a paused or removed
    Watch) the chat its messages were sent to, from the Message map."""
    configured = {w.name: w.chat_id for w in config.watches}
    chats: dict[str, int | str] = {}
    for key in posts:
        chat = configured.get(key.watch)
        if chat is None:
            chat = store.posts.chat_of(key)
        if chat is not None:
            chats[key.watch] = chat
    return chats


def _notify(
    poster: PostSender, key: PostKey, chat: int | str, title: str, changes: Sequence[str],
    report: RecheckReport, copies: HeartedCopies | None = None,
) -> bool:
    """Send a Change notice: a reply to the Post `key` in `chat` (the one place that decides
    where notices go; a Hearted copy gets it in the channel itself, not in the comments). False when Telegram refused: the change is not recorded as told, so the
    next re-check finds it again."""
    try:
        poster.reply_to_post(
            key, chat, change_notice(title, changes), in_channel=is_copy_watch(key.watch))
    except TelegramError as exc:
        report.errors.append(f"telegram: {exc}")
        log.error("watch %s: sending the change notice of %s failed: %s",
                  key.watch, key.item_id, exc)
        if copies is not None and is_copy_watch(key.watch) and isinstance(chat, int):
            copies.lost(key.item_id, chat, exc)  # deleted by hand: the next heart makes a new copy
        return False
    return True


def _tell_gone(
    store: Store, poster: PostSender, key: PostKey, chat: int | str, title: str, thread_id: str,
    report: RecheckReport, copies: HeartedCopies | None = None,
) -> bool:
    """The Change notice that the Thread is gone, once: it is remembered in the state file as
    soon as it is sent, so a marking that fails afterwards (or a crash) does not make it repeat.
    False when Telegram refused it: the next re-check tries again."""
    if store.gone_told(thread_id):
        return True
    if not _notify(poster, key, chat, title, [GONE], report, copies):
        return False
    store.set_gone_told(thread_id)
    return True


def _recheck_gone(
    config: Config, store: Store, poster: PostSender, posts: Sequence[PostKey], thread_id: str,
    report: RecheckReport, now: float, *, expired: bool = False,
    copies: HeartedCopies | None = None, hearted_chat: int | None = None,
) -> None:
    """The Thread is gone (deleted, or `expired` for longer than `expired_watch_days`): a
    Change notice (told once), every Post marked, and the Thread is no longer re-checked. If the
    notice or a marking fails the Thread is retried at its next interval (the Posts already
    marked have no messages mapped any more; the notice is not sent again once it went out)."""
    title = store.stored_title(thread_id) or f"mydealz {thread_id}"
    copy = copies.target(thread_id, hearted_chat) if copies and hearted_chat is not None else None
    if copy is not None:
        assert hearted_chat is not None
        assert copies is not None
        _recheck_gone_copy(store, poster, posts, copy, hearted_chat, title, thread_id, report,
                           now, expired, copies)
        return
    chats = _chats_of(config, store, posts)
    target = next((k for k in posts if k.watch in chats), None)
    failed = False
    if target is not None:
        failed = not _tell_gone(store, poster, target, chats[target.watch], title, thread_id,
                                report)
    for key in posts:
        if failed and key is target:
            continue  # the notice replies to this Post: it stays until the notice is out
        try:
            if expired:
                poster.mark_gone(key, EXPIRED_MARKER + "\n")
            else:
                poster.mark_gone(key, GONE_PREFIX, EXPIRED_MARKER + "\n")
        except TelegramError as exc:
            report.errors.append(f"telegram: {exc}")
            log.error("watch %s: marking %s as gone failed: %s", key.watch, thread_id, exc)
            failed = True
    if not failed and copies is not None and hearted_chat is not None:
        failed = not _end_leftover_copy(store, copies, hearted_chat, thread_id, report)
    if failed:
        store.mark_checked(thread_id, now)
        return
    store.stop_rechecking(thread_id)
    log.info("Thread %s is gone (%s); no longer re-checked", thread_id,
             "expired too long" if expired else "deleted")


def _end_leftover_copy(
    store: Store, copies: HeartedCopies, chat: int, thread_id: str, report: RecheckReport,
) -> bool:
    """A gone Thread may still have a copy record that is not a copy to tell and mark: one
    begun but not sent in full (what was sent of it is deleted), or one marked just before a
    crash (nothing left to do but forget it). False when Telegram refused the deletion: the
    next re-check tries again."""
    if store.posts.copy(SOURCE, thread_id, chat) is None:
        return True
    try:
        copies.end(thread_id, chat)
    except TelegramError as exc:
        report.errors.append(f"telegram: {exc}")
        log.error("ending the Hearted copy of %s failed: %s", thread_id, exc)
        return False
    return True


def _recheck_gone_copy(
    store: Store, poster: PostSender, posts: Sequence[PostKey], copy: PostKey, chat: int,
    title: str, thread_id: str, report: RecheckReport, now: float, expired: bool,
    copies: HeartedCopies,
) -> None:
    """A Thread with a Hearted copy is gone: the Change notice replies to the copy, which is
    marked "Nicht mehr verfügbar" (a Thread deleted or Expired too long alike; it stays in the
    Hearted chat); the Posts of the Watches are only dropped from the map, they are not edited
    any more."""
    try:
        if not _tell_gone(store, poster, copy, chat, title, thread_id, report, copies):
            store.mark_checked(thread_id, now)
            return
        poster.mark_gone(copy, GONE + "\n", EXPIRED_MARKER + "\n")
    except TelegramError as exc:
        report.errors.append(f"telegram: {exc}")
        log.error("marking the Hearted copy of %s as gone failed: %s", thread_id, exc)
        store.mark_checked(thread_id, now)
        return
    copies.finish(thread_id, chat)  # it stays in the chat, marked; following ends
    for key in posts:
        store.posts.delete_messages(key)
    store.stop_rechecking(thread_id)
    log.info("Thread %s is gone (%s); no longer re-checked", thread_id,
             "expired too long" if expired else "deleted")


def _recheck_update(
    chats: Mapping[str, int | str], store: Store, poster: PostSender, posts: Sequence[PostKey],
    thread: Thread, description: str, expired_since: float | None, report: RecheckReport,
    now: float, *, watches: Mapping[str, Watch] | None = None, copies: HeartedCopies | None = None,
    hearted_chat: int | None = None,
) -> None:
    """Edit every Post of the Thread (`chats`: each Post's Watch's chat; `watches`: the configured
    Watches by name). Each Post shows the Match reason of its own Watch, recomputed from the
    description now; the Post of a Watch that is paused or removed, or whose Match rule the Thread no longer passes,
    keeps the one it shows. A Post
    that fails is retried at the next interval, the others are done. Then one Change notice for a price
    change or the Thread becoming Expired or active again."""
    if thread.group_name is None:  # the page named no default group: keep the list page's
        name, url_name = store.stored_group(thread.thread_id)
        thread = replace(thread, group_name=name, group_url_name=url_name)
    watches = watches if watches is not None else {}
    post = build_post(thread, description)
    reasons = {
        key.watch: hits for key in posts
        if (watch := watches.get(key.watch)) is not None
        and match_rule_passes(watch, thread, description)
        and (hits := match_hits(watch, thread, description))
    }
    copy: PostKey | None = None
    if copies is not None and hearted_chat is not None:
        try:
            copy = copies.sync(
                thread.thread_id, hearted_chat, post, SURPLUS_TEXT, reasons=reasons,
                keep=[k.watch for k in posts if k.watch not in watches])
        except TelegramError as exc:  # sent or edited at the next re-check
            report.errors.append(f"telegram: {exc}")
            log.error("copying %s into the Hearted chat failed: %s", thread.thread_id, exc)
        if copy is None and copies.exists(thread.thread_id, hearted_chat):
            store.mark_checked(thread.thread_id, now)  # the copy comes first: try again later
            return
        if copy is not None:
            posts = []  # the copy is the Post that is edited, the Watches' Posts are left alone
    for key in posts:
        chat = chats.get(key.watch)
        if chat is None:  # no message of it is mapped any more: nothing to edit
            continue
        watch = watches.get(key.watch)
        # a Watch that is gone, or whose Match rule the Thread no longer passes, keeps the line
        shown = replace(post, match_reason=(
            match_reason_line(match_hits(watch, thread, description))
            if watch is not None and match_rule_passes(watch, thread, description)
            else store.posts.match_reason(key)))
        try:
            poster.update_post(key, chat, shown, SURPLUS_TEXT)
        except TelegramError as exc:
            report.errors.append(f"telegram: {exc}")
            log.error("watch %s: updating %s failed: %s", key.watch, thread.thread_id, exc)
    price = price_text(thread.price)
    changes = _changes(store.notice_price(thread.thread_id), price, expired_since, thread)
    target = next((k for k in posts if k.watch in chats), None)
    notify_to: tuple[PostKey, int | str] | None = None
    if copy is not None:
        assert hearted_chat is not None
        notify_to = (copy, hearted_chat)
    elif target is not None:
        notify_to = (target, chats[target.watch])
    if changes and notify_to is not None and not _notify(
        poster, notify_to[0], notify_to[1], thread.title, changes, report, copies
    ):
        store.mark_checked(thread.thread_id, now)  # told again at the next re-check
        return
    store.set_notice_price(thread.thread_id, price)
    if thread.is_expired and expired_since is None:
        store.set_expired_since(thread.thread_id, now)
    elif not thread.is_expired and expired_since is not None:
        store.set_expired_since(thread.thread_id, None)
    store.mark_checked(thread.thread_id, now)


def _changes(
    shown_price: str | None, price: str, expired_since: float | None, thread: Thread
) -> list[str]:
    """The changes that matter since the Posts last showed `shown_price` and `expired_since`
    (None: not recorded yet, so no price change is known): the price, either direction, and
    Expired turning on or off. Temperature and the rest are only edited in."""
    changes = []
    if shown_price is not None and shown_price != price:
        changes.append(price_change(shown_price or NO_PRICE, price or NO_PRICE))
    if thread.is_expired and expired_since is None:
        changes.append(EXPIRED)
    elif not thread.is_expired and expired_since is not None:
        changes.append(AVAILABLE_AGAIN)
    return changes
