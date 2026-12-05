"""One poll cycle over all due searches (the orchestrator)."""

from __future__ import annotations

import hashlib
import logging
import random
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

import httpx
from tgpost import (
    AdminWarner,
    DiscussionAccessError,
    PostCurrentProgress,
    PostSender,
    Poster,
    TelegramError,
)

from .client import Blocked, FetchError, KaClient, ListingGone, search_url
from .config import Config, Search
from .matcher import matches
from .models import Listing, ListingStub
from .parser import ParseError, category_of_url, parse_listing_page, parse_search_page
from .posting import (
    FILTER_MISMATCH_TEXT,
    GONE_PREFIX,
    SURPLUS_TEXT,
    build_post,
    make_poster,
    post_key,
)
from .store import Record, Store

log = logging.getLogger(__name__)

JITTER = 0.3  # each wait is the interval +-30 %
BACKOFF_BASE = 300.0


@dataclass
class SearchState:
    next_due: float = 0.0
    failures: int = 0


@dataclass
class RuntimeState:
    """In-memory scheduling state, kept across cycles by the long-running loop."""

    searches: dict[str, SearchState] = field(default_factory=dict)
    last_warning: dict[str, float] = field(default_factory=dict)
    post_current: set[str] = field(default_factory=set)  # post the current matches that have no Post
    # The back-off is written by the Source thread (a cycle) and by Admin chat checks that hit a
    # block (another thread): both go through this lock.
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def for_search(self, name: str) -> SearchState:
        return self.searches.setdefault(name, SearchState())

    def record_blocked(self, names: Iterable[str], now: float, backoff_max: float) -> float:
        """The site blocked a request: back the searches `names` off, as a blocked scan does
        (at most `backoff_max` seconds). Returns the longest delay."""
        delay = 0.0
        with self.lock:
            for name in names:
                st = self.for_search(name)
                st.failures += 1
                st.next_due = now + backoff_delay(st.failures, backoff_max)
                delay = max(delay, backoff_delay(st.failures, backoff_max))
        return delay

    def record_polled(self, name: str, next_due: float) -> None:
        with self.lock:
            st = self.for_search(name)
            st.failures = 0
            st.next_due = next_due

    def backing_off(self) -> bool:
        with self.lock:
            return any(st.failures for st in self.searches.values())


@dataclass
class _Pass:
    """How far a "Post current matches" pass over one search is."""

    done: int = 0
    total: int | None = None  # None while the result pages are still read
    posted: int = 0


@dataclass
class SearchReport:
    name: str
    seen: int = 0
    opened: int = 0
    matches: int = 0
    errors: list[str] = field(default_factory=list)

    def line(self) -> str:
        return (
            f"search={self.name} seen={self.seen} opened={self.opened} "
            f"matches={self.matches} errors={len(self.errors)}"
        )


def _hash(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def backoff_delay(failures: int, backoff_max: float) -> float:
    return float(min(BACKOFF_BASE * 2 ** (failures - 1), backoff_max))


def _next_poll(clock: Callable[[], float], rng: random.Random, interval: float) -> float:
    return clock() + interval * rng.uniform(1 - JITTER, 1 + JITTER)


def run_cycle(
    config: Config,
    store: Store,
    client: httpx.Client,
    *,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    state: RuntimeState | None = None,
    dry_run: bool = False,
    rng: random.Random | None = None,
    out: Callable[[str], None] = print,
    ka: KaClient | None = None,
    should_stop: Callable[[], bool] = lambda: False,
    stop_reason: Callable[[], str] = lambda: "shutting down",
    poster: PostSender | Poster | None = None,
    poll_hearts: bool = True,
    progress: PostCurrentProgress | None = None,
) -> list[SearchReport]:
    """Run every search that is due once. Never raises for per-search problems.

    `ka` lets the caller share one politeness state (request pacing) across cycles and
    startup; `poster` the long-lived Telegram client of a long-running process (it knows
    which chats are channels with comments); `poll_hearts` reads the hearts at the start of the cycle when `poster` is a `Poster` (a view
    of a shared bot cannot: its owner reads them); `should_stop` is checked between searches, result pages and listings, never mid-send:
    it is true at shutdown and while a change of the settings waits (`stop_reason` says which).
    A search it cuts short is not marked polled (it is due again at once), a first run that was
    cut is not marked seeded, and a "Post current matches" pass stays pending: the next cycle
    continues, and what was posted already is not posted again.
    `progress` hears how a "Post current matches" request of a search goes (not in a dry run).
    """
    state = state if state is not None else RuntimeState()
    rng = rng or random.Random()
    ka = ka if ka is not None else KaClient(client, sleep, rng)
    if dry_run:
        poster = None
    elif poster is None:
        poster = make_poster(client, config.bot_token or "", sleep, ka, clock, store)
    runner = _Runner(
        config, store, ka, poster, clock, state, dry_run, out, should_stop,
        None if dry_run else progress, stop_reason,
    )
    read_hearts = poster.poll_reactions if poll_hearts and isinstance(poster, Poster) else None
    reports: list[SearchReport] = []
    if read_hearts is not None and any(
        clock() >= state.for_search(s.name).next_due for s in config.searches
    ):
        runner.poll_reactions(read_hearts)  # hearts set since the last cycle decide what is rechecked
    for search in config.searches:
        if should_stop():
            break
        st = state.for_search(search.name)
        if clock() < st.next_due:
            continue
        report = SearchReport(search.name)
        try:
            if runner.run_search(search, report):
                state.record_polled(search.name, _next_poll(clock, rng, config.interval))
        except Blocked as exc:
            delay = state.record_blocked([search.name], clock(), config.backoff_max)
            report.errors.append(f"blocked: {exc}")
            log.warning("search %s blocked (%s); backing off %.0fs", search.name, exc, delay)
            runner.interrupted(search.name, f"blocked: {exc}")
            runner.warn(
                "blocked",
                f"Kleinanzeigen: the site appears to block requests (search "
                f"'{search.name}'): {exc}. Backing off.",
            )
        except Exception as exc:  # noqa: BLE001 - isolate failures per search
            log.exception("search %s failed", search.name)
            report.errors.append(f"{type(exc).__name__}: {exc}")
            runner.interrupted(search.name, f"{type(exc).__name__}: {exc}")
            with state.lock:
                st.next_due = _next_poll(clock, rng, config.interval)
        log.info(report.line())
        reports.append(report)
    return reports


class _Runner:
    def __init__(
        self,
        config: Config,
        store: Store,
        ka: KaClient,
        poster: PostSender | None,
        clock: Callable[[], float],
        state: RuntimeState,
        dry_run: bool,
        out: Callable[[str], None],
        should_stop: Callable[[], bool],
        progress: PostCurrentProgress | None = None,
        stop_reason: Callable[[], str] = lambda: "shutting down",
    ) -> None:
        self.config = config
        self.store = store
        self.ka = ka
        self.poster = poster
        self.clock = clock
        self.state = state
        self.dry_run = dry_run
        self.out = out
        self.should_stop = should_stop
        self.stop_reason = stop_reason
        self.stopped = False  # the search in hand was cut short by `should_stop`
        self.progress = progress
        self._pass: tuple[str, _Pass] | None = None  # the "Post current matches" pass under way
        self._warner = AdminWarner(
            poster, config.admin_chat_id, clock, state.last_warning, dry_run=dry_run, out=out,
        )

    def warn(self, kind: str, text: str) -> None:
        self._warner.warn(kind, text)

    def poll_reactions(self, read: Callable[[], None]) -> None:
        try:
            read()
        except TelegramError as exc:
            log.warning("could not read reactions: %s", exc)

    def interrupted(self, name: str, reason: str | None) -> None:
        """The search `name` stopped early: tell it to the pass that was under way, if any."""
        if self._pass is None or self._pass[0] != name or self.progress is None:
            return
        _, run = self._pass
        self._pass = None
        self.progress.interrupted(name, run.done, run.total, run.posted, reason)

    def _finished(self, name: str) -> None:
        if self._pass is None or self.progress is None:
            return
        _, run = self._pass
        self._pass = None
        self.progress.finished(name, run.done, run.posted)

    def _stop_now(self) -> bool:
        """A checkpoint: True (and remembered) when the search in hand is to stop here."""
        if self.should_stop():
            self.stopped = True
        return self.stopped

    def run_search(self, search: Search, report: SearchReport) -> bool:
        """Scan and re-check one search. False when `should_stop` cut it short: it is not
        polled yet, the caller leaves it due."""
        self.stopped = False
        fetched: set[str] = set()  # listings fetched this cycle (not fetched twice)
        if self._scan(search, report, fetched) and not self.dry_run:
            self._recheck(search, report, fetched)
        return not self.stopped

    def _recheck(self, search: Search, report: SearchReport, fetched: set[str]) -> None:
        """Re-fetch every watched listing the results page did not already bring along."""
        for rec in self.store.watched(search.name):
            if self._stop_now():
                return
            if rec.ad_id in fetched or rec.url is None:
                continue
            fetched.add(rec.ad_id)
            try:
                self._refresh(search, rec, rec.url, rec.teaser_hash, report)
            except FetchError as exc:
                report.errors.append(str(exc))
                log.warning("search %s: %s", search.name, exc)

    def _scan(self, search: Search, report: SearchReport, fetched: set[str]) -> bool:
        """Process the results page. False when the search must stop (layout, Telegram down)."""
        # "Post current matches": read what a seeding reads, judge every listing that has no
        # Post yet (whatever was decided before), through the normal send path
        forced = not self.dry_run and search.name in self.state.post_current
        self._pass = (search.name, _Pass()) if forced else None
        if forced and self.progress is not None:
            self.progress.reading(search.name, 1, self.config.seed_pages)
        page = parse_search_page(self.ka.get_page(search_url(search)))
        if not page.stubs:
            if page.no_results:
                self.store.mark_seeded(search.name)
                self.state.post_current.discard(search.name)  # nothing online to post
                if self._pass is not None:
                    self._pass = (search.name, _Pass(total=0))
                    self._finished(search.name)
                return True
            self.warn(
                "layout",
                f"Kleinanzeigen: search '{search.name}' returned a page with no listings and "
                "no 'no results' message. The site layout probably changed.",
            )
            report.errors.append("layout change: no listings parsed")
            self.interrupted(search.name, "layout change: no listings parsed")
            return False

        stubs = list(page.stubs)
        seeding = not self.dry_run and not self.store.is_seeded(search.name)
        if seeding or forced:
            for n in range(2, self.config.seed_pages + 1):
                if self._stop_now():
                    break
                if forced and self.progress is not None:
                    self.progress.reading(search.name, n, self.config.seed_pages)
                more = parse_search_page(self.ka.get_page(search_url(search, n)))
                if not more.stubs:
                    break
                known = {s.ad_id for s in stubs}
                stubs.extend(s for s in more.stubs if s.ad_id not in known)
        elif not self.dry_run:
            self._read_until_known(search, page.stubs, stubs, report)
        if self.stopped:  # cut while reading pages: nothing judged, the next cycle starts over
            self.interrupted(search.name, self.stop_reason())
            return False
        report.seen = len(stubs)
        if self._pass is not None:
            self._pass[1].total = len(stubs)
            if self.progress is not None:
                self.progress.checking(search.name, 0, len(stubs), 0)

        if seeding and not forced and (not search.backfill or self.store.is_quiet(search.name)):
            for stub in stubs:
                if self.store.get(search.name, stub.ad_id) is None:  # a Hearted listing keeps its record
                    self.store.save(
                        search.name, stub.ad_id,
                        teaser_hash=_hash(stub.title, stub.teaser),
                        desc_hash=None, matched=None, notified=False,
                    )
            self.store.mark_seeded(search.name)
            log.info("search %s: seeded %d listings silently", search.name, len(stubs))
            return True

        ok = True
        for stub in stubs:
            if self._stop_now():
                break
            matches_before = report.matches
            try:
                if not self._handle(search, stub, report, fetched, force=forced):
                    ok = False
                    break
            except FetchError as exc:
                report.errors.append(str(exc))
                log.warning("search %s: %s", search.name, exc)
            self._judged(search.name, report.matches - matches_before)
        if seeding and not self.stopped:  # a cut first run goes on where it stopped
            self.store.mark_seeded(search.name)
        if forced and ok and not self.stopped:
            self.state.post_current.discard(search.name)  # an interrupted pass stays pending
            self._finished(search.name)
        elif forced:
            last_error = report.errors[-1] if report.errors else None
            self.interrupted(
                search.name, self.stop_reason() if ok and self.stopped else last_error)
        return ok

    def _judged(self, name: str, posted: int) -> None:
        """One more listing of the pass is judged, `posted` of it sent (0 or 1)."""
        if self._pass is None or self.progress is None:
            return
        run = self._pass[1]
        run.done += 1
        run.posted += posted
        assert run.total is not None
        self.progress.checking(name, run.done, run.total, run.posted)

    def _tail_is_known(self, search: Search, page_stubs: Sequence[ListingStub]) -> bool:
        """True when the last non-TOP listing of a page is already stored (a page of only TOP
        ads counts as known). Any known listing higher up proves nothing: an old ad that was
        bumped can sit near the top."""
        organic = [s for s in page_stubs if not s.is_top]
        return not organic or self.store.get(search.name, organic[-1].ad_id) is not None

    def _read_until_known(
        self, search: Search, first: Sequence[ListingStub], stubs: list[ListingStub],
        report: SearchReport,
    ) -> None:
        """Normal poll: append further result pages to `stubs` until a page ends in a known
        listing. With more than one page, `stubs` ends up oldest first, so an interrupted
        cycle leaves the newest listings unknown and the next poll pages down to the gap again."""
        pages = 1
        reached = self._tail_is_known(search, first)
        while not reached:
            if pages >= self.config.max_pages:
                log.warning(
                    "search %s: read %d result pages without reaching a known listing; "
                    "listings may have been missed", search.name, self.config.max_pages,
                )
                break
            if self._stop_now():
                break
            try:
                more = parse_search_page(self.ka.get_page(search_url(search, pages + 1)))
            except FetchError as exc:
                report.errors.append(str(exc))
                log.warning("search %s: %s", search.name, exc)
                break
            known = {s.ad_id for s in stubs}
            new = [s for s in more.stubs if s.ad_id not in known]
            if not new:  # empty, or a repeat of the last page (out-of-range pages do that)
                break
            stubs.extend(new)
            pages += 1
            reached = self._tail_is_known(search, more.stubs)
        if pages > 1:
            stubs.reverse()

    def _handle(
        self, search: Search, stub: ListingStub, report: SearchReport,
        fetched: set[str] | None = None, *, force: bool = False,
    ) -> bool:
        """Process one stub. Returns False when the search should stop (Telegram down).
        `force`: judge it again even if the teaser (or the description) is unchanged; what
        has a Post stays as it is."""
        teaser_hash = _hash(stub.title, stub.teaser)
        rec = self.store.get(search.name, stub.ad_id)
        if rec is not None and rec.watched and not self.dry_run:
            if fetched is not None:
                fetched.add(stub.ad_id)
            self._refresh(search, rec, stub.url, teaser_hash, report)
            return True
        category = category_of_url(stub.url)
        sent_or_partial = rec is not None and (rec.notified or rec.matched is True)
        if not sent_or_partial and not search.categories.allows(category):
            # A known non-match, saved so that paging can stop at it. The hash names the
            # category, so a listing moved to an allowed category differs and is opened again.
            self._save(search, stub.ad_id, _hash(stub.title, stub.teaser, f"category {category}"),
                       None, False, False)
            return True
        if rec is not None:
            if rec.notified:
                return True
            if rec.matched is not True and rec.teaser_hash == teaser_hash and not force:
                return True
        listing = self._fetch(stub.url)
        report.opened += 1
        desc_hash = _hash(listing.title, listing.description, listing.price_text)
        if rec is not None and rec.matched is False and rec.desc_hash == desc_hash and not force:
            self._save(search, stub.ad_id, teaser_hash, desc_hash, False, False)
            return True  # only the teaser moved: title, description and price are as before
        is_match = matches(search, listing)
        if not is_match:
            self._save(search, stub.ad_id, teaser_hash, desc_hash, False, False)
            return True
        report.matches += 1
        if self.dry_run:
            self._print_match(search, stub, listing)
            return True
        return self._post(search, stub.ad_id, stub.url, teaser_hash, desc_hash, listing, rec, report)

    def _fetch(self, url: str) -> Listing:
        try:
            return parse_listing_page(self.ka.get_listing_page(url))
        except ParseError as exc:
            self.warn(
                "layout",
                f"Kleinanzeigen: could not parse listing page {url} ({exc}). "
                "The site layout probably changed.",
            )
            raise FetchError(f"{url}: {exc}") from exc

    def _save(
        self, search: Search, ad_id: str, teaser_hash: str, desc_hash: str | None,
        matched: bool, notified: bool, url: str | None = None,
    ) -> None:
        self.store.save(
            search.name, ad_id,
            teaser_hash=teaser_hash, desc_hash=desc_hash, matched=matched, notified=notified,
            url=url,
        )

    def _post(
        self, search: Search, ad_id: str, url: str, teaser_hash: str, desc_hash: str,
        listing: Listing, rec: Record | None, report: SearchReport,
    ) -> bool:
        """Send a matching listing (resuming a partial send). False: stop the search."""
        assert self.poster is not None

        def save(matched: bool, notified: bool) -> None:
            self._save(search, ad_id, teaser_hash, desc_hash, matched, notified, url)

        try:  # tgpost resumes from the progress it stored for this Post
            self.poster.send_post(
                search.chat_id, post_key(search.name, ad_id), build_post(listing, url),
                lambda _: save(True, False),
            )
        except DiscussionAccessError as exc:
            save(True, False)
            report.errors.append(f"telegram: {exc}")
            log.error(
                "search %s: sending %s failed: %s. Add the bot to the channel's discussion "
                "group as an admin. Will retry next cycle (the album is not sent again).",
                search.name, ad_id, exc,
            )
            return False
        except TelegramError as exc:
            save(True, False)
            report.errors.append(f"telegram: {exc}")
            log.error("search %s: sending %s failed: %s", search.name, ad_id, exc)
            return False
        save(True, True)
        return True

    def _refresh(
        self, search: Search, rec: Record, url: str, teaser_hash: str, report: SearchReport
    ) -> None:
        """Re-fetch a watched listing and bring its Telegram post in line with it.

        Gone -> caption marked, no longer tracked. No longer matching -> post deleted (stays
        watched). Matching -> edited in place, or posted again if it had been deleted.
        Telegram failures are logged and retried next cycle; they never stop the search.
        """
        assert self.poster is not None
        ad_id = rec.ad_id
        try:
            listing = self._fetch(url)
        except ListingGone:
            self._gone(search, rec)
            return
        report.opened += 1
        desc_hash = _hash(listing.title, listing.description, listing.price_text)
        is_match = matches(search, listing, check_category=False)  # hearted: the category rule is waived
        key = post_key(search.name, ad_id)
        mapped = self.store.posts.messages(key)
        if rec.notified and not mapped:
            # Marked as sent, but no message is mapped any more (deleted by hand, or a crash
            # between the deletes and clear_post): the old send progress is meaningless.
            self.store.clear_post(search.name, ad_id)
            reset = self.store.get(search.name, ad_id)
            assert reset is not None
            rec = reset
        posted = rec.notified and bool(mapped)
        try:
            if mapped and not is_match:  # a full post or a partial send: nothing may stay behind
                self.poster.delete_post(key, FILTER_MISMATCH_TEXT)
                self.store.clear_post(search.name, ad_id)
                log.info("search %s: %s no longer matches; post deleted", search.name, ad_id)
            elif posted and not is_match:
                self.poster.delete_post(key, FILTER_MISMATCH_TEXT)
                self.store.clear_post(search.name, ad_id)
                log.info("search %s: %s no longer matches; post deleted", search.name, ad_id)
            elif posted:
                self.poster.update_post(
                    key, search.chat_id, build_post(listing, url), SURPLUS_TEXT)
            elif is_match:
                report.matches += 1
                self._post(search, ad_id, url, teaser_hash, desc_hash, listing, rec, report)
                return
        except TelegramError as exc:
            report.errors.append(f"telegram: {exc}")
            log.error("search %s: updating %s failed: %s", search.name, ad_id, exc)
            return
        if posted and is_match:
            self._save(search, ad_id, teaser_hash, desc_hash, True, True, url=url)
        else:
            self._save(search, ad_id, teaser_hash, desc_hash, False, False, url=url)

    def _gone(self, search: Search, rec: Record) -> None:
        assert self.poster is not None
        try:
            if rec.notified:
                self.poster.mark_gone(post_key(search.name, rec.ad_id), GONE_PREFIX)
        except TelegramError as exc:
            log.error("search %s: marking %s as gone failed: %s", search.name, rec.ad_id, exc)
            return  # still watched: retried next cycle
        self.store.posts.delete_messages(post_key(search.name, rec.ad_id))
        self.store.set_watched(search.name, rec.ad_id, False)
        log.info("search %s: %s is gone; no longer tracked", search.name, rec.ad_id)

    def _print_match(self, search: Search, stub: ListingStub, listing: Listing) -> None:
        self.out(f"[{search.name}] MATCH {listing.title}")
        self.out(f"  price: {listing.price_text or '-'}  location: {listing.location}  "
                 f"seller: {listing.seller_type}  top: {stub.is_top}  photos: {len(listing.photo_urls)}")
        self.out(f"  {stub.url}")
        snippet = listing.description.replace("\n", " ")
        self.out(f"  {snippet[:200]}")
