"""Test doubles for code that reads mydealz: Thread JSON, list pages, a fake site."""

from __future__ import annotations

import html as _html
import json
from typing import Any

import httpx

CHAT = 5


def thread_json(thread_id: int, title: str = "Ein Deal", **over: Any) -> dict[str, Any]:
    """The JSON of one Thread as embedded in the page (the fields the Source reads)."""
    base: dict[str, Any] = {
        "threadId": str(thread_id), "titleSlug": f"deal-{thread_id}", "title": title,
        "type": "Deal", "price": 19.99, "nextBestPrice": 29.99, "percentage": 0,
        "shipping": {"isFree": True, "price": 0}, "temperature": 42, "isHot": False,
        "isExpired": False, "isGone": False, "deletedAt": None, "publishedAt": 1796384937,
        "merchant": {"merchantName": "Shop"},
        "mainGroup": {"threadGroupName": "Elektronik", "threadGroupUrlName": "elektronik"},
        "mainImage": {"path": "threads/raw/abc12", "name": f"{thread_id}_1", "ext": "raw"},
        "voucherCode": "", "isLocal": False, "selectedLocations": {"isNational": True},
        "listCardDescription": "Teaser", "shareableLink": f"https://www.mydealz.de/share-deal/{thread_id}",
    }
    return {**base, **over}


def alles_page(*threads: dict[str, Any]) -> str:
    items = "".join(
        "<div class=\"js-vue3\" data-vue3='"
        + _html.escape(json.dumps({"name": "ThreadMainListItemNormalizer",
                                   "props": {"thread": t}}), quote=True)
        + "'></div>"
        for t in threads
    )
    return f"<html><body>{items}</body></html>"


class FakeMydealz:
    """Serves `/alles` from `threads` (or `body`) with `status`; records the requests."""

    def __init__(self) -> None:
        self.threads: list[dict[str, Any]] = []
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.body: str | None = None  # serve this page instead of the built one
        self.transport = httpx.MockTransport(self._handle)
        self.client = httpx.Client(transport=self.transport)

    def _handle(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        assert req.url.host == "www.mydealz.de", req.url
        assert req.url.path == "/alles"
        text = self.body if self.body is not None else alles_page(*self.threads)
        return httpx.Response(self.status, text=text)
