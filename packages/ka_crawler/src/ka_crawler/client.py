"""Kleinanzeigen HTTP client: URL building, polite delays, response classification."""

from __future__ import annotations

import logging
import random
import re
import threading
from collections.abc import Callable
from urllib.parse import quote, urlparse

import httpx

from .config import Search
from .models import BASE_URL
from .parser import looks_like_challenge

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
HEADERS = {"User-Agent": USER_AGENT, "Accept-Language": "de-DE,de;q=0.9"}
DELAY_RANGE = (2.0, 5.0)


class Blocked(Exception):
    """403/429 or a captcha/challenge page."""


class FetchError(Exception):
    """Any other failure to fetch a page (404, 5xx, network)."""


class ListingGone(FetchError):
    """The listing was deleted: 404/410, or Kleinanzeigen redirected away from /s-anzeige/."""


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower().replace("ä", "ae").replace("ö", "oe")
                  .replace("ü", "ue").replace("ß", "ss")).strip("-")


_AD_TYPE_SEGMENTS = {"offer": "anzeige:angebote", "seek": "anzeige:gesuche"}


def search_url(search: Search, page: int = 1) -> str:
    """Nationwide: /s-<term>/k0; with a location id: /s-<city>/<term>/k0l<id>r<radius>, or
    /s-<term>/k0l<id>r<radius> when no city name is known. `ad_type` offer / seek adds an
    `anzeige:angebote` / `anzeige:gesuche` segment after the city, before the term; page n > 1
    adds `seite:n` right after it (/s-<city>/anzeige:gesuche/seite:2/<term>/k0...; without a city
    the first segment is `s-anzeige:gesuche` or `s-seite:n`, then the other follows). When
    Kleinanzeigen filters one category for us (`categories.url_id`), `k0` becomes `k0c<id>`."""
    slug = _slug(search.location or search.location_label or "")
    term = quote(re.sub(r"\s+", "-", search.term.strip().lower()), safe="-")
    filters = [
        *([_AD_TYPE_SEGMENTS[search.ad_type]] if search.ad_type != "any" else []),
        *([f"seite:{page}"] if page > 1 else []),
    ]
    if slug:
        segments = [f"s-{slug}", *filters, term]
    elif filters:  # no city slug: "s-" joins directly with the first filter segment
        segments = [f"s-{filters[0]}", *filters[1:], term]
    else:
        segments = [f"s-{term}"]
    path = "/".join(segments)
    url_id = search.categories.url_id  # a single included category: filtered by the site
    area = "k0" if url_id is None else f"k0c{url_id}"
    if search.location_id is not None:
        area += f"l{search.location_id}r{search.radius_km}"
    return f"{BASE_URL}/{path}/{area}?sortingField=SORTING_DATE"


class KaClient:
    """Wraps an httpx.Client; sleeps 2-5 s (injected sleep) between page requests. Safe to share
    between threads (the Source's thread and the Admin chat's checks): requests go one at a
    time, so the pacing holds across all of them."""

    def __init__(
        self,
        http: httpx.Client,
        sleep: Callable[[float], None],
        rng: random.Random | None = None,
    ) -> None:
        self._http = http
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._requested = False
        self._lock = threading.Lock()

    def _get(self, url: str, *, politely: bool = True, listing: bool = False) -> httpx.Response:
        with self._lock:
            return self._get_locked(url, politely=politely, listing=listing)

    def _get_locked(
        self, url: str, *, politely: bool = True, listing: bool = False
    ) -> httpx.Response:
        if politely and self._requested:
            self._sleep(self._rng.uniform(*DELAY_RANGE))
        if politely:
            self._requested = True
        # Kleinanzeigen sets cookies that flip later pages to an A/B "astro" layout this
        # parser does not know. Stay cookie-less so every request gets the same layout.
        self._http.cookies.clear()
        log.info("GET %s", url)
        try:
            resp = self._http.get(url, headers=HEADERS)
        except httpx.HTTPError as exc:
            raise FetchError(f"{url}: {exc}") from exc
        if resp.status_code in (403, 429):
            raise Blocked(f"HTTP {resp.status_code} from {url}")
        if listing and _status_says_gone(resp):
            raise ListingGone(f"listing gone: HTTP {resp.status_code} from {url}")
        if resp.status_code != 200:
            raise FetchError(f"HTTP {resp.status_code} from {url}")
        if listing:
            # A challenge page may sit behind a redirect: check it before judging the path.
            if looks_like_challenge(resp.text):
                raise Blocked(f"challenge page from {url}")
            if not resp.url.path.startswith("/s-anzeige/"):
                raise ListingGone(f"listing gone: redirected to {resp.url.path} from {url}")
        return resp

    def get_page(self, url: str) -> str:
        """Fetch an HTML page; raises Blocked on a challenge page."""
        text = self._get(url).text
        if looks_like_challenge(text):
            raise Blocked(f"challenge page from {url}")
        return text

    def get_listing_page(self, url: str) -> str:
        """Fetch a listing page; raises ListingGone when the ad no longer exists."""
        text = self._get(url, listing=True).text
        if looks_like_challenge(text):
            raise Blocked(f"challenge page from {url}")
        return text

    def get_json(self, url: str) -> object:
        try:
            return self._get(url).json()
        except ValueError as exc:
            raise FetchError(f"{url}: invalid JSON") from exc

    def download(self, url: str) -> bytes:
        """Download an image (no politeness delay: static image CDN)."""
        return self._get(url, politely=False).content


def _status_says_gone(resp: httpx.Response) -> bool:
    """A deleted ad answers 404/410, or 301s to a category page (when redirects were not
    followed; a followed redirect is judged by the final page in `_get`)."""
    if resp.status_code in (404, 410):
        return True
    if 300 <= resp.status_code < 400:
        target = urlparse(resp.headers.get("location", "")).path
        return not target.startswith("/s-anzeige/")
    return False
