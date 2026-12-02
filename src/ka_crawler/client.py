"""Kleinanzeigen HTTP client: URL building, polite delays, response classification."""

from __future__ import annotations

import logging
import random
import re
from collections.abc import Callable
from urllib.parse import quote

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


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower().replace("ä", "ae").replace("ö", "oe")
               .replace("ü", "ue").replace("ß", "ss")).strip("-")
    return s or "anzeigen"


def search_url(search: Search, page: int = 1) -> str:
    slug = _slug(search.location or search.location_label or "")
    term = quote(re.sub(r"\s+", "-", search.term.strip().lower()), safe="-")
    paging = f"/seite:{page}" if page > 1 else ""
    return (
        f"{BASE_URL}/s-{slug}{paging}/{term}/k0l{search.location_id}r{search.radius_km}"
        "?sortingField=SORTING_DATE"
    )


class KaClient:
    """Wraps an httpx.Client; sleeps 2-5 s (injected sleep) between page requests."""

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

    def _get(self, url: str, *, politely: bool = True) -> httpx.Response:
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
        if resp.status_code != 200:
            raise FetchError(f"HTTP {resp.status_code} from {url}")
        return resp

    def get_page(self, url: str) -> str:
        """Fetch an HTML page; raises Blocked on a challenge page."""
        text = self._get(url).text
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
