"""mydealz HTTP client: one polite GET per page, response classification."""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from typing import NamedTuple

import httpx

from .models import BASE_URL

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
HEADERS = {"User-Agent": USER_AGENT, "Accept-Language": "de-DE,de;q=0.9"}
ALLES_URL = f"{BASE_URL}/alles"
DELAY_RANGE = (2.0, 5.0)  # seconds before a Thread page request, as Kleinanzeigen's page delay


def thread_page_url(thread_id: str) -> str:
    """The Thread page address; the site redirects it to `/deals/<slug>-<id>`."""
    return f"{BASE_URL}/share-deal/{thread_id}"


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

    def get_thread_page(self, thread_id: str) -> Page:
        """The Thread page (`/share-deal/<id>`, the client follows the redirect to
        `/deals/<slug>-<id>`), after a polite 2-5 s pause: the previous request, the list page
        or another Thread page, was just before."""
        self._sleep(self._rng.uniform(*DELAY_RANGE))
        return self.get_page(thread_page_url(thread_id))

    def download(self, url: str) -> bytes:
        """Download an image (static image host, no list-page politeness needed)."""
        try:
            resp = self._http.get(url, headers=HEADERS)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise FetchError(f"{url}: {exc}") from exc
        return resp.content
