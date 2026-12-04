"""mydealz HTTP client: one polite GET per page, response classification."""

from __future__ import annotations

import logging

import httpx

from .detect import BLOCK_STATUSES
from .models import BASE_URL

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
HEADERS = {"User-Agent": USER_AGENT, "Accept-Language": "de-DE,de;q=0.9"}
ALLES_URL = f"{BASE_URL}/alles"


class FetchError(Exception):
    """A page could not be fetched (HTTP error status, network failure)."""


class Blocked(FetchError):
    """The site refused the request (HTTP 403/429)."""


class MdClient:
    def __init__(self, http: httpx.Client) -> None:
        self._http = http

    def get_page(self, url: str) -> str:
        log.info("GET %s", url)
        try:
            resp = self._http.get(url, headers=HEADERS)
        except httpx.HTTPError as exc:
            raise FetchError(f"{url}: {exc}") from exc
        if resp.status_code in BLOCK_STATUSES:
            raise Blocked(f"HTTP {resp.status_code} from {url}")
        if resp.status_code != 200:
            raise FetchError(f"HTTP {resp.status_code} from {url}")
        return resp.text

    def download(self, url: str) -> bytes:
        """Download an image (static image host, no list-page politeness needed)."""
        try:
            resp = self._http.get(url, headers=HEADERS)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise FetchError(f"{url}: {exc}") from exc
        return resp.content
