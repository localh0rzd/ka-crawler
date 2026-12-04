"""Test doubles for code that reads mydealz: Thread JSON, list and Thread pages, a fake site."""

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
        "listCardDescription": "Teaser",
        "shareableLink": f"https://www.mydealz.de/share-deal/{thread_id}",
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


def thread_page(description_html: str = "", thread: dict[str, Any] | None = None) -> str:
    """A Thread page: the Thread's own data (`thread`, given as the list JSON) and its description
    sit where the live site has them. Like the live page it has no `mainGroup`: the group is the
    `isDefault` entry of `groups`."""
    detail = {**(thread or {}), "threadDetails": {"preparedHtmlDescription": description_html}}
    group = detail.pop("mainGroup", None)  # a Thread page has no `mainGroup`, only `groups`
    if group:
        detail["groups"] = [
            {**group, "isDefault": True, "isDiscussion": False},
            {"threadGroupName": "Sonstiges", "threadGroupUrlName": "sonstiges",
             "isDefault": False, "isDiscussion": False},
        ]
    state = {"threadDetail": detail}
    script = f"window.__INITIAL_STATE__ = {json.dumps(state)};"
    return f"<html><body><script>{script}</script></body></html>"


class FakeMydealz:
    """Serves `/alles` from `threads` (or `body`) with `status`; `/alles?page=N` (N >= 2) from
    `older_pages[N - 2]` (an empty page beyond them); `/hot` (redirecting to `/trending` like the
    site) from `hot_threads` (default: the same as `threads`, so it adds nothing new); and
    `/deals/<slug>-<id>` (a slug other than the Thread's `titleSlug` is redirected with a 301 to
    the canonical address like the site; `/deals/<id>` without a slug answers 410 like the site;
    `/share-deal/` is not served: requesting it fails) from `descriptions` (thread id -> description HTML;
    default empty) and the Thread's current data (the one in `threads`, `older_pages` or
    `hot_threads`, or `thread_data[id]`), or `thread_body` with `thread_status` for all of them;
    a Thread id in `deleted` answers 410 with a page without Thread, like the site; records the
    requests."""

    def __init__(self) -> None:
        self.threads: list[dict[str, Any]] = []
        self.older_pages: list[list[dict[str, Any]]] = []
        self.hot_threads: list[dict[str, Any]] | None = None
        self.hot_status = 200
        self.older_status: dict[int, int] = {}  # page number -> status to serve it with
        self.descriptions: dict[str, str] = {}
        self.thread_data: dict[str, dict[str, Any]] = {}  # thread id -> JSON for its Thread page
        self.deleted: set[str] = set()  # thread ids whose page answers 410
        self.thread_errors: dict[str, int] = {}  # thread id -> status to answer (no page)
        self.requests: list[httpx.Request] = []
        self._target_ids: set[int] = set()  # ids of the requests that followed a 301
        self._redirect_targets: set[str] = set()
        self.status = 200
        self.body: str | None = None  # serve this page instead of the built one
        self.thread_status = 200
        self.thread_body: str | None = None  # serve this Thread page instead of the built one
        self.transport = httpx.MockTransport(self._handle)
        self.client = httpx.Client(transport=self.transport, follow_redirects=True)

    @property
    def list_requests(self) -> list[httpx.Request]:
        """The list page requests: `/alles` (any page) and `/hot` (the redirect is not counted)."""
        return [r for r in self.requests if r.url.path in ("/alles", "/hot")]

    @property
    def thread_requests(self) -> list[httpx.Request]:
        """The `/deals/<slug>-<id>` requests as the crawler made them (the canonical address a
        301 led to is not counted)."""
        return [r for r in self.requests
                if r.url.path.startswith("/deals/") and id(r) not in self._target_ids]

    def _handle(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        assert req.url.host == "www.mydealz.de", req.url
        path = req.url.path
        if path == "/alles":
            page = int(req.url.params.get("page", "1"))
            if page >= 2:
                older = self.older_pages[page - 2] if page - 2 < len(self.older_pages) else []
                return httpx.Response(self.older_status.get(page, 200), text=alles_page(*older))
            text = self.body if self.body is not None else alles_page(*self.threads)
            return httpx.Response(self.status, text=text)
        if path == "/hot":
            return httpx.Response(301, headers={"location": "/trending"})
        if path == "/trending":
            hot = self.threads if self.hot_threads is None else self.hot_threads
            return httpx.Response(self.hot_status, text=alles_page(*hot))
        assert not path.startswith("/share-deal/"), f"{path} redirects to a tracker, not served"
        assert path.startswith("/deals/"), path
        if path in self._redirect_targets:
            self._redirect_targets.discard(path)  # the canonical address after a 301
            self._target_ids.add(id(req))
        name = path[len("/deals/"):]
        slug, _, thread_id = name.rpartition("-")
        if not slug:  # `/deals/<id>` or `/deals/-<id>`: the site answers 410 even for live Threads
            return httpx.Response(410, text="<html><script>window.__INITIAL_STATE__ = {};</script>")
        if thread_id in self.deleted:
            return httpx.Response(410, text="<html><script>window.__INITIAL_STATE__ = {};</script>")
        canonical = (self._thread(thread_id) or {}).get("titleSlug", f"deal-{thread_id}")
        if slug != canonical:
            target = f"/deals/{canonical}-{thread_id}"
            self._redirect_targets.add(target)
            return httpx.Response(301, headers={"location": target})
        if thread_id in self.thread_errors:
            return httpx.Response(self.thread_errors[thread_id], text="")
        text = (self.thread_body if self.thread_body is not None
                else thread_page(self.descriptions.get(thread_id, ""), self._thread(thread_id)))
        return httpx.Response(self.thread_status, text=text)

    def _thread(self, thread_id: str) -> dict[str, Any] | None:
        if thread_id in self.thread_data:
            return self.thread_data[thread_id]
        every = [*self.threads, *(self.hot_threads or ()), *(t for p in self.older_pages for t in p)]
        return next((t for t in every if t["threadId"] == thread_id), None)
