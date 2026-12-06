"""mydealz HTTP client: one polite GET per page, response classification."""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from typing import NamedTuple

import httpx

from .detect import BLOCK_STATUSES
from .models import BASE_URL, thread_page_url

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
HEADERS = {"User-Agent": USER_AGENT, "Accept-Language": "de-DE,de;q=0.9"}
ALLES_URL = f"{BASE_URL}/alles"
HOT_URL = f"{BASE_URL}/hot"  # answers 301 to /trending; the client follows it
DELAY_RANGE = (2.0, 5.0)  # seconds before a Thread page request, as Kleinanzeigen's page delay


def alles_page_url(page: int) -> str:
    """`/alles` page `page` (1-based; page 1 has no query)."""
    return ALLES_URL if page == 1 else f"{ALLES_URL}?page={page}"


class FetchError(Exception):
    """A page could not be fetched (network failure)."""


class Page(NamedTuple):
    """What the site answered, whatever the status (`detect.classify` judges it)."""

    status: int
    text: str


class MdClient:
    def __init__(
        self,
        http: httpx.Client,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self._http = http
        self._sleep = sleep
        self._rng = rng or random.Random()

    def get_page(self, url: str) -> Page:
        log.info("GET %s", url)
        try:
            resp = self._http.get(url, headers=HEADERS)
        except httpx.HTTPError as exc:
            raise FetchError(f"{url}: {exc}") from exc
        return Page(resp.status_code, resp.text)

    def get_list_page(self, url: str) -> Page:
        """A further list page (`/alles?page=N`, `/hot`), after the same polite 2-5 s pause as
        a Thread page; page 1 of `/alles` is fetched with `get_page`, it starts the cycle."""
        self._sleep(self._rng.uniform(*DELAY_RANGE))
        return self.get_page(url)

    def get_thread_page(self, thread_id: str, slug: str | None = None) -> Page:
        """The Thread page (`/deals/<slug>-<id>`; the client follows the site's 301 to the
        canonical slug when `slug` is stale or unknown), after a polite 2-5 s pause: the previous request, the list page
        or another Thread page, was just before."""
        self._sleep(self._rng.uniform(*DELAY_RANGE))
        return self.get_page(thread_page_url(thread_id, slug))

    def resolve_link(self, url: str) -> str:
        """Where `url` (a `/visit/...` or `/share-deal/...` link of a description) finally leads,
        after a polite 2-5 s pause: a GET that follows every redirection (a HEAD would not),
        whose body is not read. The final status does not matter, the redirect chain does; but a
        block (403/429) on the first response, from mydealz itself, is a failure. Raises
        FetchError on a network failure or such a block."""
        self._sleep(self._rng.uniform(*DELAY_RANGE))
        log.info("GET %s (resolving a link)", url)
        try:
            with self._http.stream("GET", url, headers=HEADERS, follow_redirects=True) as resp:
                first = resp.history[0] if resp.history else resp
                if first.status_code in BLOCK_STATUSES:
                    raise FetchError(f"{url}: HTTP {first.status_code}")
                return str(resp.url)
        except httpx.HTTPError as exc:
            raise FetchError(f"{url}: {exc}") from exc

    def download(self, url: str) -> bytes:
        """Download an image (static image host, no list-page politeness needed)."""
        try:
            resp = self._http.get(url, headers=HEADERS)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise FetchError(f"{url}: {exc}") from exc
        return resp.content
