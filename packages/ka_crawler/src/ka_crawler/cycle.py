"""One poll cycle over all due searches (the orchestrator)."""

from __future__ import annotations

import hashlib
import logging
import random
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

import httpx
from tgpost import (
    AdminWarner,
    DiscussionAccessError,
    PostCurrentProgress,
    GONE,
    HeartedCopies,
    PostKey,
    PostSender,
    Poster,
    TelegramError,
    change_notice,
    is_copy_watch,
    match_reason_line,
    plain,
)

from .client import Blocked, FetchError, KaClient, ListingGone, search_url
from .config import Config, Search
from .matcher import match_hits, matches
from .models import Listing, ListingStub
from .parser import ParseError, category_of_url, parse_listing_page, parse_search_page
from .posting import (
    FILTER_MISMATCH_TEXT,
    GONE_PREFIX,
    SOURCE,
    SURPLUS_TEXT,
    build_post,
    make_poster,
    notice_changes,
    post_key,
)
from .store import Record, Store

log = logging.getLogger(__name__)

JITTER = 0.3  # each wait is the interval +-30 %
BACKOFF_BASE = 300.0
HEARTED = "hearted"  # the name of the report of a re-check of the Hearted listings


@dataclass
class SearchState:
    next_due: float = 0.0
    failures: int = 0


@dataclass
class RuntimeState:
    """In-memory scheduling state, kept across cycles by the long-running loop."""

    searches: dict[str, SearchState] = field(default_factory=dict)
    # the schedule of the Hearted listings, which is not that of any search: they are re-checked
    # on `hearted_interval` whatever happens to the Watch that posted them
    hearted: SearchState = field(default_factory=SearchState)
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

    def record_hearted_blocked(self, now: float, backoff_max: float) -> float:
        """The site blocked the re-check of the Hearted listings: back it off like a search."""
        with self.lock:
            self.hearted.failures += 1
            delay = backoff_delay(self.hearted.failures, backoff_max)
            self.hearted.next_due = now + delay
        return delay

    def record_hearted_checked(self, next_due: float) -> None:
        with self.lock:
            self.hearted.failures = 0
            self.hearted.next_due = next_due

    def record_polled(self, name: str, next_due: float) -> None:
        with self.lock:
            st = self.for_search(name)
            st.failures = 0
            st.next_due = next_due

    def backing_off(self) -> bool:
        with self.lock:
            return self.hearted.failures > 0 or any(
                st.failures for st in self.searches.values())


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
    hearted_chat: Callable[[], int | None] = lambda: None,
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
    `hearted_chat` says the Hearted chat as it is now (None: not set): a Hearted item is copied
    into it, and the copy is the Post that is kept up to date from then on. An item that has no
    copy yet, or whose copy has to learn of a Watch or mark an original, is brought up to date
    in this cycle whatever the `hearted_interval` says.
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
        None if dry_run else progress, stop_reason, None if dry_run else hearted_chat(),
    )
    read_hearts: Callable[[], None] | None = None
    if poll_hearts and isinstance(poster, Poster):
        own = poster

        def read_hearts() -> None:  # the reactions, then the Posts a 💩 dismissed go
            own.poll_reactions()
            own.end_dismissed(SOURCE)
    reports: list[SearchReport] = []
    runner.hearted_due = not dry_run and clock() >= state.hearted.next_due
    if read_hearts is not None and (runner.hearted_due or any(
        clock() >= state.for_search(s.name).next_due for s in config.searches
    )):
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
    if (runner.hearted_due or runner.copies_pending()) and not should_stop():
        report = SearchReport(HEARTED)
        try:
            if runner.run_hearted(report) and runner.hearted_due:
                state.record_hearted_checked(_next_poll(clock, rng, config.hearted_every))
        except Blocked as exc:
            delay = state.record_hearted_blocked(clock(), config.backoff_max)
            report.errors.append(f"blocked: {exc}")
            log.warning("re-checking Hearted listings blocked (%s); backing off %.0fs", exc, delay)
            runner.warn(
                "blocked",
                f"Kleinanzeigen: the site appears to block requests (re-check of Hearted "
                f"listings): {exc}. Backing off.",
            )
        except Exception as exc:  # noqa: BLE001 - isolate failures per pass
            log.exception("re-checking Hearted listings failed")
            report.errors.append(f"{type(exc).__name__}: {exc}")
            if runner.hearted_due:
                with state.lock:
                    state.hearted.next_due = _next_poll(clock, rng, config.hearted_every)
        if report.opened or report.errors:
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
        hearted_chat: int | None = None,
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
        # the Hearted listings are re-checked in this cycle (their `hearted_interval` has
        # passed): a Hearted listing the results page brings along is re-fetched on the way
        self.hearted_due = False
        # Hearted items whose Posts were brought up to date (one fetch) in this cycle: an item
        # several searches posted is fetched once, not once per search
        self._refreshed: set[str] = set()
        self.progress = progress
        self._pass: tuple[str, _Pass] | None = None  # the "Post current matches" pass under way
        # the Hearted chat and the copies in it (None: no Hearted chat, or a dry run)
        self.hearted_chat = hearted_chat if poster is not None else None
        self.copies = (HeartedCopies(store.posts, poster, SOURCE)
                       if poster is not None and hearted_chat is not None else None)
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
        """Scan one search. False when `should_stop` cut it short: it is not polled yet, the
        caller leaves it due."""
        self.stopped = False
        self._scan(search, report)
        return not self.stopped

    def copy_pending(self, ad_id: str) -> bool:
        return (self.copies is not None and self.hearted_chat is not None
                and self.copies.pending(ad_id, self.hearted_chat, self._followed_by(ad_id)))

    def _followed_by(self, ad_id: str, followers: Sequence[Record] | None = None) -> list[str]:
        """The Watches that follow the item without an original in the Message map (deleted for
        no longer matching): the item is Hearted for them, so the copy is made and names them.
        A Watch whose original is there counts through its heart (or has none yet)."""
        records = self.store.followers(ad_id) if followers is None else followers
        return [r.search_name for r in records
                if not self.store.posts.is_posted(post_key(r.search_name, ad_id))]

    def copies_pending(self) -> bool:
        """Some followed item has a Hearted copy to send or to bring up to date with a heart
        (from the state file alone)."""
        if self.copies is None or self.hearted_chat is None:
            return False
        return self.copies.has_stopped(self.hearted_chat) or any(
            self.copy_pending(ad_id) for ad_id, url in self.store.followed() if url is not None)

    def run_hearted(self, report: SearchReport) -> bool:
        """Re-fetch every followed Hearted listing of every Watch (configured, paused or
        removed) that this cycle has not brought up to date yet (the results page of a search
        did). Only the items whose Hearted copy is pending when `hearted_due` is false. False
        when `should_stop` cut it short: the next cycle starts it again."""
        self.stopped = False
        if self.copies is not None and self.hearted_chat is not None:
            self.copies.end_stopped(self.hearted_chat)  # following stopped: the copies go
        for ad_id, url in self.store.followed():
            if self._stop_now():
                return False
            if ad_id in self._refreshed or url is None:
                continue
            if not self.hearted_due and not self.copy_pending(ad_id):
                continue
            try:
                self._refresh_item(ad_id, url, None, "", report)
            except FetchError as exc:
                report.errors.append(str(exc))
                log.warning("hearted %s: %s", ad_id, exc)
        return True

    def _scan(self, search: Search, report: SearchReport) -> bool:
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
                if not self._handle(search, stub, report, force=forced):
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
        self, search: Search, stub: ListingStub, report: SearchReport, *, force: bool = False,
    ) -> bool:
        """Process one stub. Returns False when the search should stop (Telegram down).
        `force`: judge it again even if the teaser (or the description) is unchanged; what
        has a Post stays as it is."""
        if self.store.posts.is_dismissed(post_key(search.name, stub.ad_id)):
            return True  # 💩 on its Post: this search never posts the item again
        teaser_hash = _hash(stub.title, stub.teaser)
        rec = self.store.get(search.name, stub.ad_id)
        if rec is not None and rec.watched and not self.dry_run:
            if self.hearted_due and stub.ad_id not in self._refreshed:
                self._refresh_item(stub.ad_id, stub.url, search, teaser_hash, report)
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
        listing: Listing, rec: Record | None, report: SearchReport, *, shows_reason: bool = True,
    ) -> bool:
        """Send a matching listing (resuming a partial send). False: stop the search.
        `shows_reason` False: the listing does not match any more (it is sent again only to
        carry a Change notice) and the Post shows no Match reason."""
        assert self.poster is not None

        def save(matched: bool, notified: bool) -> None:
            self._save(search, ad_id, teaser_hash, desc_hash, matched, notified, url)

        try:  # tgpost resumes from the progress it stored for this Post
            self.poster.send_post(
                search.chat_id, post_key(search.name, ad_id),
                build_post(listing, url, match_hits(search, listing) if shows_reason else ()),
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
        self.store.set_notice_state(
            ad_id, listing.title, listing.price_text, listing.reserved, search.name)
        return True

    def _refresh_item(
        self, ad_id: str, url: str, origin: Search | None, teaser_hash: str, report: SearchReport
    ) -> None:
        """Re-fetch a Hearted listing once and bring the Post of every search that follows it up
        to date. `origin` is the search whose results page brought the listing (its stub's `url`
        and `teaser_hash` are used for its record); None for a re-check from the stored URLs.
        A search that is not configured (paused, removed) has its Post edited only.

        Gone -> every Post marked, no longer tracked. Telegram failures are logged and retried
        next cycle; they never stop the search.
        """
        self._refreshed.add(ad_id)
        followers = self.store.followers(ad_id)
        try:
            listing = self._fetch(url)
        except ListingGone:
            self._gone(ad_id, followers, report)
            return
        report.opened += 1
        self._sync_copy(ad_id, listing, url, report, self._followed_by(ad_id, followers),
                        self._copy_reasons(followers, listing),
                        [r.search_name for r in followers if self._configured(r.search_name) is None])
        for rec in followers:
            search = next((s for s in self.config.searches if s.name == rec.search_name), None)
            if search is None:  # paused or removed: edited only, never judged or deleted
                self._edit_unconfigured(rec, listing, url, report)
                continue
            own = origin is not None and search.name == origin.name
            self._apply(
                search, rec, listing,
                url if own or rec.url is None else rec.url,
                teaser_hash if own else rec.teaser_hash, report,
            )
        self._notify(ad_id, followers, listing, url, report)

    def _sync_copy(
        self, ad_id: str, listing: Listing, url: str, report: SearchReport,
        followed_by: Sequence[str] = (), reasons: Mapping[str, Sequence[str]] | None = None,
        keep: Sequence[str] = (),
    ) -> None:
        """Send the Hearted copy of the item, or bring it up to date (it is the one Post that is
        edited once it exists). `reasons`: the Match reason of each Watch it still matches (see
        `_copy_reasons`); `keep`: the Watches that are paused or removed, whose lines
        stay as the copy shows them. A Telegram failure is retried at the next re-check."""
        if self.copies is None or self.hearted_chat is None:
            return
        try:
            self.copies.sync(
                ad_id, self.hearted_chat, build_post(listing, url), SURPLUS_TEXT, followed_by,
                reasons, keep)
        except TelegramError as exc:
            report.errors.append(f"telegram: {exc}")
            log.error("copying %s into the Hearted chat failed: %s", ad_id, exc)

    def _copy_reasons(self, followers: Sequence[Record], listing: Listing) -> dict[str, tuple[str, ...]]:
        """The hits of every configured Watch that follows the item and that the listing still
        matches (the category rule waived, as for a Hearted item's Post); a Watch with an empty
        Match rule, or one that is paused or removed, has none."""
        reasons: dict[str, tuple[str, ...]] = {}
        for rec in followers:
            search = self._configured(rec.search_name)
            if search is not None and matches(search, listing, check_category=False):
                if hits := match_hits(search, listing):
                    reasons[search.name] = hits
        return reasons

    def _copy_target(self, ad_id: str) -> tuple[PostKey, int] | None:
        """The Hearted copy a Change notice replies to, and the Hearted chat: sent in full and
        still tracked."""
        if self.copies is None or self.hearted_chat is None:
            return None
        key = self.copies.target(ad_id, self.hearted_chat)
        return None if key is None else (key, self.hearted_chat)

    def _has_copy(self, ad_id: str) -> bool:
        """The item has a Hearted copy: the original is not edited any more."""
        return (self.copies is not None and self.hearted_chat is not None
                and self.copies.exists(ad_id, self.hearted_chat))

    def _configured(self, name: str) -> Search | None:
        return next((s for s in self.config.searches if s.name == name), None)

    def _send_notice(
        self, key: PostKey, chat: int | str, text: str, report: SearchReport,
    ) -> bool:
        """Send a Change notice as a reply to the Post `key` in `chat`: the one place that
        decides where notices go. A Hearted copy gets it in the channel itself, not in the
        comments. False when Telegram refused: the change is not recorded as told, so the next
        re-check finds it again."""
        assert self.poster is not None
        try:
            self.poster.reply_to_post(key, chat, text, in_channel=is_copy_watch(key.watch))
        except TelegramError as exc:
            report.errors.append(f"telegram: {exc}")
            log.error("search %s: sending the change notice of %s failed: %s",
                      key.watch, key.item_id, exc)
            if (is_copy_watch(key.watch) and self.copies is not None
                    and isinstance(chat, int)):  # a copy deleted by hand: the next heart makes a new one
                self.copies.lost(key.item_id, chat, exc)
            return False
        return True

    def _notify(
        self, ad_id: str, followers: Sequence[Record], listing: Listing, url: str,
        report: SearchReport,
    ) -> None:
        """After a re-check: one Change notice if price or reserved changed since the Post
        last showed it (the baseline kept in the state file, so a restart sends none for what
        was already told). Without a baseline the first re-check only records it."""
        base = next((r for r in followers if r.price_text is not None), None)
        if base is not None:
            changes = notice_changes(
                base.price_text or "", bool(base.reserved), listing)
            if changes:
                if (self._copy_target(ad_id) is None and self.copies is not None
                        and self.hearted_chat is not None
                        and self.copies.exists(ad_id, self.hearted_chat)):
                    return  # the copy comes first (still being sent): told to it next time
                target = self._notice_target(ad_id, followers, listing, url, report)
                if target is None:
                    return
                key, chat = target
                if not self._send_notice(key, chat, change_notice(listing.title, changes), report):
                    return
        self.store.set_notice_state(ad_id, listing.title, listing.price_text, listing.reserved)

    def _notice_target(
        self, ad_id: str, followers: Sequence[Record], listing: Listing, url: str, report: SearchReport
    ) -> tuple[PostKey, int | str] | None:
        """The Post a Change notice replies to and its chat: the first follower's Post that is
        in the Message map. If none is (it was deleted for no longer matching), the item is
        posted again in the chat of its first configured Watch first. None: nowhere to post.
        An item with a Hearted copy: the copy (and the Hearted chat), whatever became of the
        originals."""
        copy = self._copy_target(ad_id)
        if copy is not None:
            return copy
        for rec in followers:
            key = post_key(rec.search_name, rec.ad_id)
            chat = self.store.posts.chat_of(key)
            if chat is not None:
                return key, chat
        for rec in followers:
            search = self._configured(rec.search_name)
            if search is None:
                continue
            desc_hash = _hash(listing.title, listing.description, listing.price_text)
            reset = self.store.get(rec.search_name, rec.ad_id) or rec
            if self._post(
                search, rec.ad_id, rec.url or url, reset.teaser_hash, desc_hash, listing, reset,
                report, shows_reason=matches(search, listing, check_category=False),
            ):
                # kept though it does not match: later passes edit it, they do not delete it
                self._save(search, rec.ad_id, reset.teaser_hash, desc_hash, False, True,
                           rec.url or url)
                return post_key(search.name, rec.ad_id), search.chat_id
            return None
        return None

    def _edit_unconfigured(
        self, rec: Record, listing: Listing, url: str, report: SearchReport
    ) -> None:
        """Bring the Post of a Watch that is paused or removed up to date: edited in the chat
        its messages were sent to. Whether it still matches is not judged (the Watch's rules
        are not in the configuration), so the Post is never deleted for that."""
        assert self.poster is not None
        if self._has_copy(rec.ad_id):  # the copy is the Post that is edited
            return
        key = post_key(rec.search_name, rec.ad_id)
        chat = self.store.posts.chat_of(key)
        if chat is None:  # nothing of it is in the Message map: nothing to edit
            return
        try:
            # its rules are not known: the Post keeps the Match reason it shows
            post = replace(build_post(listing, url), match_reason=self.store.posts.match_reason(key))
            self.poster.update_post(key, chat, post, SURPLUS_TEXT)
        except TelegramError as exc:
            report.errors.append(f"telegram: {exc}")
            log.error("search %s: updating %s failed: %s", rec.search_name, rec.ad_id, exc)

    def _apply(
        self, search: Search, rec: Record, listing: Listing, url: str, teaser_hash: str,
        report: SearchReport,
    ) -> None:
        """Bring the search's Post of a re-fetched Hearted listing in line with it. No longer
        matching -> post deleted (the item stays Hearted). Matching -> edited in place, or posted
        again if it had been deleted."""
        assert self.poster is not None
        ad_id = rec.ad_id
        desc_hash = _hash(listing.title, listing.description, listing.price_text)
        is_match = matches(search, listing, check_category=False)  # hearted: the category rule is waived
        key = post_key(search.name, ad_id)
        mapped = self.store.posts.is_posted(key)  # its button message alone is not a Post
        if rec.notified and not mapped:
            # Marked as sent, but no message is mapped any more (deleted by hand, or a crash
            # between the deletes and clear_post): the old send progress is meaningless.
            self.store.clear_post(search.name, ad_id)
            reset = self.store.get(search.name, ad_id)
            assert reset is not None
            rec = reset
        posted = rec.notified and bool(mapped)
        kept = posted and rec.matched is False  # reposted for a Change notice: not judged again
        copied = self._has_copy(ad_id)  # then the copy is edited, never the original
        try:
            if kept:
                if not copied:
                    shown = (build_post(listing, url, match_hits(search, listing)) if is_match
                             else replace(build_post(listing, url),  # the rule no longer passes:
                                          match_reason=self.store.posts.match_reason(key)))  # as shown
                    self.poster.update_post(key, search.chat_id, shown, SURPLUS_TEXT)
            elif mapped and not is_match:  # a full post or a partial send: nothing may stay behind
                self.poster.delete_post(key, FILTER_MISMATCH_TEXT)
                self.store.clear_post(search.name, ad_id)
                log.info("search %s: %s no longer matches; post deleted", search.name, ad_id)
            elif posted and not is_match:
                self.poster.delete_post(key, FILTER_MISMATCH_TEXT)
                self.store.clear_post(search.name, ad_id)
                log.info("search %s: %s no longer matches; post deleted", search.name, ad_id)
            elif posted:
                if not copied:
                    self.poster.update_post(
                        key, search.chat_id, build_post(listing, url, match_hits(search, listing)),
                        SURPLUS_TEXT)
            elif is_match and not copied:
                report.matches += 1
                self._post(search, ad_id, url, teaser_hash, desc_hash, listing, rec, report)
                return
        except TelegramError as exc:
            report.errors.append(f"telegram: {exc}")
            log.error("search %s: updating %s failed: %s", search.name, ad_id, exc)
            return
        if posted and is_match:
            self._save(search, ad_id, teaser_hash, desc_hash, True, True, url=url)
        elif kept:
            self._save(search, ad_id, teaser_hash, desc_hash, False, True, url=url)
        else:
            self._save(search, ad_id, teaser_hash, desc_hash, False, False, url=url)

    def _tell_gone(
        self, ad_id: str, key: PostKey, chat: int | str, followers: Sequence[Record],
        report: SearchReport,
    ) -> bool:
        """The Change notice that the listing is gone, once: it is remembered in the state file
        as soon as it is sent, so a marking that fails afterwards (or a crash) does not make it
        repeat. False when Telegram refused it: the next re-check tries again."""
        if self.store.gone_told(ad_id):
            return True
        title = next((r.title for r in followers if r.title), None) or f"Kleinanzeigen {ad_id}"
        if not self._send_notice(key, chat, change_notice(title, [GONE]), report):
            return False
        self.store.set_gone_told(ad_id)
        return True

    def _tell_gone_plainly(
        self, ad_id: str, followers: Sequence[Record], report: SearchReport
    ) -> bool:
        """No Post of the item is in the Message map (it was deleted for no longer matching, or
        by hand), so there is nothing to reply to and a gone listing cannot be posted again in
        full: a plain message, in the chat of the first Watch that is still configured. Without
        such a Watch the item just stops being followed. False when Telegram refused it."""
        assert self.poster is not None
        if self.store.gone_told(ad_id):
            return True
        search = next((s for r in followers if (s := self._configured(r.search_name))), None)
        if search is None:
            return True
        title = next((r.title for r in followers if r.title), None) or f"Kleinanzeigen {ad_id}"
        url = next((r.url for r in followers if r.url), None)
        text = change_notice(title, [GONE, *([url] if url else [])])
        try:
            self.poster.send_warning(search.chat_id, text)
        except TelegramError as exc:
            report.errors.append(f"telegram: {exc}")
            log.error("search %s: telling that %s is gone failed: %s", search.name, ad_id, exc)
            return False
        self.store.set_gone_told(ad_id)
        return True

    def _gone(self, ad_id: str, followers: Sequence[Record], report: SearchReport) -> None:
        """The listing is gone: a Change notice (a reply to the first Post that is in the
        Message map, told once), every following search's Post marked and dropped from the map,
        and the item is no longer Hearted. If the notice or a marking fails the item stays
        Hearted and is retried next cycle (the notice is not sent again once it went out). An
        item with a Hearted copy: the notice replies to the copy, which is marked (it stays in
        the Hearted chat); the originals are no longer edited, only dropped from the map."""
        assert self.poster is not None
        copy = self._copy_target(ad_id)
        if copy is not None:
            self._gone_copied(ad_id, followers, copy, report)
            return
        target = next((r for r in followers
                       if self.store.posts.chat_of(post_key(r.search_name, ad_id)) is not None), None)
        failed = False
        if target is not None:
            key = post_key(target.search_name, ad_id)
            chat = self.store.posts.chat_of(key)
            assert chat is not None
            failed = not self._tell_gone(ad_id, key, chat, followers, report)
        else:
            failed = not self._tell_gone_plainly(ad_id, followers, report)
        for rec in followers:
            if failed and rec is target:
                continue  # the notice replies to this Post: it stays until the notice is out
            key = post_key(rec.search_name, ad_id)
            try:
                if rec.notified:
                    self.poster.mark_gone(key, GONE_PREFIX)
            except TelegramError as exc:
                report.errors.append(f"telegram: {exc}")
                log.error("search %s: marking %s as gone failed: %s", rec.search_name, ad_id, exc)
                failed = True
                continue
            self.store.posts.delete_messages(key)
        if failed or not self._end_leftover_copy(ad_id, report):
            return
        self.store.set_watched(ad_id, False)
        log.info("%s is gone; no longer tracked", ad_id)

    def _end_leftover_copy(self, ad_id: str, report: SearchReport) -> bool:
        """A gone item may still have a copy record that is not a copy to tell and mark: one
        that was begun but not sent in full (what was sent of it is deleted), or one that was
        marked just before a crash (nothing left to do but forget it). False when Telegram
        refused the deletion: the next re-check tries again."""
        if self.copies is None or self.hearted_chat is None:
            return True
        if self.store.posts.copy(SOURCE, ad_id, self.hearted_chat) is None:
            return True
        try:
            self.copies.end(ad_id, self.hearted_chat)
        except TelegramError as exc:
            report.errors.append(f"telegram: {exc}")
            log.error("ending the Hearted copy of %s failed: %s", ad_id, exc)
            return False
        return True

    def _gone_copied(
        self, ad_id: str, followers: Sequence[Record], copy: tuple[PostKey, int],
        report: SearchReport,
    ) -> None:
        assert self.poster is not None
        key, chat = copy
        try:
            if not self._tell_gone(ad_id, key, chat, followers, report):
                return
            self.poster.mark_gone(key, GONE_PREFIX)
        except TelegramError as exc:
            report.errors.append(f"telegram: {exc}")
            log.error("marking the Hearted copy of %s as gone failed: %s", ad_id, exc)
            return
        assert self.copies is not None
        self.copies.finish(ad_id, chat)  # it stays in the chat, marked; following ends
        for rec in followers:
            self.store.posts.delete_messages(post_key(rec.search_name, ad_id))
        self.store.set_watched(ad_id, False)
        log.info("%s is gone; no longer tracked", ad_id)

    def _print_match(self, search: Search, stub: ListingStub, listing: Listing) -> None:
        self.out(f"[{search.name}] MATCH {listing.title}")
        self.out(f"  price: {listing.price_text or '-'}  location: {listing.location}  "
                 f"seller: {listing.seller_type}  top: {stub.is_top}  photos: {len(listing.photo_urls)}")
        self.out(f"  {stub.url}")
        if hits := match_hits(search, listing):
            self.out(f"  {plain(match_reason_line(hits))}")
        snippet = listing.description.replace("\n", " ")
        self.out(f"  {snippet[:200]}")
