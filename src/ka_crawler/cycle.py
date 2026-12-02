"""One poll cycle over all due searches (the orchestrator)."""

from __future__ import annotations

import hashlib
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx

from .client import Blocked, FetchError, KaClient, search_url
from .config import Config, Search
from .matcher import matches
from .models import Listing, ListingStub
from .notifier import DiscussionAccessError, Notifier, SendProgress, TelegramError
from .parser import ParseError, parse_listing_page, parse_search_page
from .store import Store

log = logging.getLogger(__name__)

POLL_INTERVAL = 300.0
JITTER = 0.3
BACKOFF_BASE = 300.0
BACKOFF_MAX = 6 * 3600.0
WARNING_INTERVAL = 3600.0
SEED_PAGES = 3


@dataclass
class SearchState:
    next_due: float = 0.0
    failures: int = 0


@dataclass
class RuntimeState:
    """In-memory scheduling state, kept across cycles by the long-running loop."""

    searches: dict[str, SearchState] = field(default_factory=dict)
    last_warning: dict[str, float] = field(default_factory=dict)

    def for_search(self, name: str) -> SearchState:
        return self.searches.setdefault(name, SearchState())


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


def backoff_delay(failures: int) -> float:
    return float(min(BACKOFF_BASE * 2 ** (failures - 1), BACKOFF_MAX))


def _next_poll(clock: Callable[[], float], rng: random.Random) -> float:
    return clock() + POLL_INTERVAL * rng.uniform(1 - JITTER, 1 + JITTER)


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
    notifier: Notifier | None = None,
) -> list[SearchReport]:
    """Run every search that is due once. Never raises for per-search problems.

    `ka` lets the caller share one politeness state (request pacing) across cycles and
    startup; `notifier` the long-lived Telegram client of a long-running process (it knows
    which chats are channels with comments); `should_stop` is checked between searches and between listings, never mid-send.
    """
    state = state if state is not None else RuntimeState()
    rng = rng or random.Random()
    ka = ka if ka is not None else KaClient(client, sleep, rng)
    if dry_run:
        notifier = None
    elif notifier is None:
        notifier = Notifier(client, config.bot_token or "", sleep, ka, clock, store)
    runner = _Runner(config, store, ka, notifier, clock, state, dry_run, out, should_stop)
    reports: list[SearchReport] = []
    for search in config.searches:
        if should_stop():
            break
        st = state.for_search(search.name)
        if clock() < st.next_due:
            continue
        report = SearchReport(search.name)
        try:
            runner.run_search(search, report)
            st.failures = 0
            st.next_due = _next_poll(clock, rng)
        except Blocked as exc:
            st.failures += 1
            st.next_due = clock() + backoff_delay(st.failures)
            report.errors.append(f"blocked: {exc}")
            log.warning("search %s blocked (%s); backing off %.0fs",
                        search.name, exc, backoff_delay(st.failures))
            runner.warn(
                "blocked",
                f"ka-crawler: Kleinanzeigen appears to block requests (search "
                f"'{search.name}'): {exc}. Backing off.",
            )
        except Exception as exc:  # noqa: BLE001 - isolate failures per search
            log.exception("search %s failed", search.name)
            report.errors.append(f"{type(exc).__name__}: {exc}")
            st.next_due = _next_poll(clock, rng)
        log.info(report.line())
        reports.append(report)
    return reports


class _Runner:
    def __init__(
        self,
        config: Config,
        store: Store,
        ka: KaClient,
        notifier: Notifier | None,
        clock: Callable[[], float],
        state: RuntimeState,
        dry_run: bool,
        out: Callable[[str], None],
        should_stop: Callable[[], bool],
    ) -> None:
        self.config = config
        self.store = store
        self.ka = ka
        self.notifier = notifier
        self.clock = clock
        self.state = state
        self.dry_run = dry_run
        self.out = out
        self.should_stop = should_stop

    def warn(self, kind: str, text: str) -> None:
        now = self.clock()
        last = self.state.last_warning.get(kind)
        if last is not None and now - last < WARNING_INTERVAL:
            return
        if self.dry_run:
            self.state.last_warning[kind] = now
            self.out(f"WARNING: {text}")
            return
        if self.notifier is None or self.config.admin_chat_id is None:
            self.state.last_warning[kind] = now
            log.warning("no admin chat configured; warning not sent: %s", text)
            return
        try:
            self.notifier.send_warning(self.config.admin_chat_id, text)
        except TelegramError as exc:
            # not recorded: a failed send must not silence the warning for an hour
            log.error("could not send admin warning: %s", exc)
            return
        self.state.last_warning[kind] = now

    def run_search(self, search: Search, report: SearchReport) -> None:
        page = parse_search_page(self.ka.get_page(search_url(search)))
        if not page.stubs:
            if page.no_results:
                self.store.mark_seeded(search.name)
                return
            self.warn(
                "layout",
                f"ka-crawler: search '{search.name}' returned a page with no listings and "
                "no 'no results' message. The site layout probably changed.",
            )
            report.errors.append("layout change: no listings parsed")
            return

        stubs = list(page.stubs)
        seeding = not self.dry_run and not self.store.is_seeded(search.name)
        if seeding:
            for n in range(2, SEED_PAGES + 1):
                more = parse_search_page(self.ka.get_page(search_url(search, n)))
                if not more.stubs:
                    break
                known = {s.ad_id for s in stubs}
                stubs.extend(s for s in more.stubs if s.ad_id not in known)
        report.seen = len(stubs)

        if seeding and not search.backfill:
            for stub in stubs:
                self.store.save(
                    search.name, stub.ad_id,
                    teaser_hash=_hash(stub.title, stub.teaser),
                    desc_hash=None, matched=None, notified=False,
                )
            self.store.mark_seeded(search.name)
            log.info("search %s: seeded %d listings silently", search.name, len(stubs))
            return

        for stub in stubs:
            if self.should_stop():
                break
            try:
                if not self._handle(search, stub, report):
                    break
            except FetchError as exc:
                report.errors.append(str(exc))
                log.warning("search %s: %s", search.name, exc)
        if seeding:
            self.store.mark_seeded(search.name)

    def _handle(self, search: Search, stub: ListingStub, report: SearchReport) -> bool:
        """Process one stub. Returns False when the search should stop (Telegram down)."""
        teaser_hash = _hash(stub.title, stub.teaser)
        rec = self.store.get(search.name, stub.ad_id)
        if rec is not None:
            if rec.notified:
                return True
            if rec.matched is not True and rec.teaser_hash == teaser_hash:
                return True
        try:
            listing = parse_listing_page(self.ka.get_page(stub.url))
        except ParseError as exc:
            self.warn(
                "layout",
                f"ka-crawler: could not parse listing page {stub.url} ({exc}). "
                "The site layout probably changed.",
            )
            raise FetchError(f"{stub.url}: {exc}") from exc
        report.opened += 1
        desc_hash = _hash(listing.title, listing.description, listing.price_text)

        def save(matched: bool, notified: bool, progress: SendProgress | None = None) -> None:
            self.store.save(
                search.name, stub.ad_id,
                teaser_hash=teaser_hash, desc_hash=desc_hash, matched=matched, notified=notified,
                album_sent=progress.album_sent if progress else None,
                chunks_sent=progress.chunks_sent if progress else None,
                post_ids=progress.post_ids if progress else None,
            )

        if rec is not None and rec.matched is False and rec.desc_hash == desc_hash:
            save(False, False)  # only the teaser moved: title, description and price are as before
            return True
        is_match = matches(search, listing)
        if not is_match:
            save(False, False)
            return True
        report.matches += 1
        if self.dry_run:
            self._print_match(search, stub, listing)
            return True
        assert self.notifier is not None
        resume = SendProgress(rec.album_sent, rec.chunks_sent, rec.post_ids) if rec is not None else SendProgress()
        try:
            self.notifier.send_listing(
                search.chat_id, listing, stub.url, resume,
                lambda p: save(True, False, p),
            )
        except DiscussionAccessError as exc:
            save(True, False)
            report.errors.append(f"telegram: {exc}")
            log.error(
                "search %s: sending %s failed: %s. Add the bot to the channel's discussion "
                "group as an admin. Will retry next cycle (the album is not sent again).",
                search.name, stub.ad_id, exc,
            )
            return False
        except TelegramError as exc:
            save(True, False)
            report.errors.append(f"telegram: {exc}")
            log.error("search %s: sending %s failed: %s", search.name, stub.ad_id, exc)
            return False
        save(True, True)
        return True

    def _print_match(self, search: Search, stub: ListingStub, listing: Listing) -> None:
        self.out(f"[{search.name}] MATCH {listing.title}")
        self.out(f"  price: {listing.price_text or '-'}  location: {listing.location}  "
                 f"seller: {listing.seller_type}  top: {stub.is_top}  photos: {len(listing.photo_urls)}")
        self.out(f"  {stub.url}")
        snippet = listing.description.replace("\n", " ")
        self.out(f"  {snippet[:200]}")
