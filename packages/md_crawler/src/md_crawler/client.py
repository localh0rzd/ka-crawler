"""mydealz HTTP client: one polite GET per page, response classification."""

from __future__ import annotations

import logging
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


class FetchError(Exception):
    """A page could not be fetched (network failure)."""


class Page(NamedTuple):
    """What the site answered, whatever the status (`detect.classify` judges it)."""

    status: int
    text: str


class MdClient:
    def __init__(self, http: httpx.Client) -> None:
        self._http = http

    def get_page(self, url: str) -> Page:
        log.info("GET %s", url)
        try:
            resp = self._http.get(url, headers=HEADERS)
        except httpx.HTTPError as exc:
            raise FetchError(f"{url}: {exc}") from exc
        return Page(resp.status_code, resp.text)

    def download(self, url: str) -> bytes:
        """Download an image (static image host, no list-page politeness needed)."""
        try:
            resp = self._http.get(url, headers=HEADERS)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise FetchError(f"{url}: {exc}") from exc
        return resp.content
