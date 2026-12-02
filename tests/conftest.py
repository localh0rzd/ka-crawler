"""Shared test world: fixtures served through httpx.MockTransport, fake clock, recorder."""

from __future__ import annotations

import html as htmllib
import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from email import message_from_bytes
from pathlib import Path
from typing import Any

import httpx
import pytest

from ka_crawler.config import Config, MatchRule, Search
from ka_crawler.store import Store

FIXTURES = Path(__file__).parent / "fixtures"
TOKEN = "123:TESTTOKEN"
CHAT = 111
ADMIN = 999


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# name -> (ad id, fixture file)
LISTINGS = {
    "private_vb": ("3588464633", "listing_private_vb.html"),
    "commercial": ("3476469144", "listing_commercial.html"),
    "top": ("3455551834", "listing_top.html"),
    "free": ("3588387278", "listing_free.html"),
    "zu_verschenken": ("3588107027", "listing_zu_verschenken.html"),
    "no_photos": ("3587590928", "listing_no_photos.derived.html"),
}


def listing_id(name: str) -> str:
    return LISTINGS[name][0]


def listing_html(name: str) -> str:
    return fixture_text(LISTINGS[name][1])


def with_description(page: str, text: str) -> str:
    body = htmllib.escape(text).replace("\n", "<br />")
    return re.sub(
        r'(<p id="viewad-description-text".*?>).*?(</p>)',
        lambda m: m.group(1) + body + m.group(2),
        page, count=1, flags=re.DOTALL,
    )


def with_price(page: str, text: str) -> str:
    return re.sub(
        r'(id="viewad-price">).*?(</h2>)',
        lambda m: m.group(1) + text + m.group(2),
        page, count=1, flags=re.DOTALL,
    )


# --- derived search pages -------------------------------------------------------------
_REAL_SEARCH = fixture_text("search_results.html")
_ARTICLES = re.findall(r"<article.*?</article>", _REAL_SEARCH, re.DOTALL)
_TEMPLATE = _ARTICLES[1]  # a normal, non-TOP listing
_TEMPLATE_ID = "3588464633"
_TEMPLATE_HREF = "/s-anzeige/triban-rc-100-rennrad-silber/3588464633-217-4260"
_TEMPLATE_TITLE = "Triban RC 100 Rennrad silber"
_TEMPLATE_TEASER = (
    "Ich verkaufe hier mein Triban RC 100 Rennrad in der Farbe Silber. "
    "Es ist ein zuverlässiger..."
)
assert _TEMPLATE_ID in _TEMPLATE and _TEMPLATE_TEASER in _TEMPLATE


@dataclass(frozen=True)
class Item:
    ad_id: str
    title: str = "Some listing"
    teaser: str = "teaser text"
    top: bool = False


def item(name: str, teaser: str | None = None, top: bool = False) -> Item:
    ad_id = listing_id(name)
    return Item(ad_id, f"title {name}", teaser or f"teaser {name}", top)


def search_page(items: list[Item]) -> str:
    """A search-results page built from the real page's markup, with the given listings."""
    first = _REAL_SEARCH.index("<article")
    last = _REAL_SEARCH.rindex("</article>") + len("</article>")
    tail = _REAL_SEARCH[last:].replace(
        "&quot;topAd&quot;:[0,true]", "&quot;topAd&quot;:[0,false]"
    )
    arts = []
    flags = []
    for it in items:
        a = _TEMPLATE.replace(_TEMPLATE_HREF, f"/s-anzeige/x/{it.ad_id}-217-4260")
        a = a.replace(_TEMPLATE_ID, it.ad_id)
        a = a.replace(_TEMPLATE_TITLE, htmllib.escape(it.title))
        a = a.replace(_TEMPLATE_TEASER, htmllib.escape(it.teaser))
        arts.append(a)
        flags.append(
            f'<i hidden data-props="&quot;id&quot;:[0,{it.ad_id}],'
            f'&quot;topAd&quot;:[0,{"true" if it.top else "false"}]"></i>'
        )
    return _REAL_SEARCH[:first] + "".join(arts) + "".join(flags) + tail


# --- fake network ---------------------------------------------------------------------
@dataclass
class TgRequest:
    method: str
    json: dict[str, Any] | None = None
    fields: dict[str, str] = field(default_factory=dict)
    files: dict[str, bytes] = field(default_factory=dict)

    @property
    def text(self) -> str:
        assert self.json is not None
        return str(self.json["text"])

    @property
    def chat_id(self) -> Any:
        if self.json is not None:
            return self.json["chat_id"]
        return self.fields["chat_id"]

    @property
    def media(self) -> list[dict[str, Any]]:
        parsed: list[dict[str, Any]] = json.loads(self.fields["media"])
        return parsed


def _parse_multipart(req: httpx.Request) -> tuple[dict[str, str], dict[str, bytes]]:
    raw = b"Content-Type: " + req.headers["content-type"].encode() + b"\r\n\r\n" + req.content
    msg = message_from_bytes(raw)
    fields: dict[str, str] = {}
    files: dict[str, bytes] = {}
    for part in msg.get_payload():  # type: ignore[union-attr]
        name = part.get_param("name", header="content-disposition")
        payload = part.get_payload(decode=True)
        if part.get_filename():
            files[str(name)] = payload
        else:
            fields[str(name)] = payload.decode()
    return fields, files


class World:
    def __init__(self) -> None:
        self.search_pages: dict[int, str] = {1: search_page([])}
        self.search_status: int | None = None  # force status for search requests
        self.search_override: str | None = None  # force body for search requests
        self.listings: dict[str, str] = {}
        self.listing_status: dict[str, int] = {}
        self.location_json = fixture_text("location.json")
        self.location_status: int | None = None
        self.tg: list[TgRequest] = []
        self.tg_script: Callable[[TgRequest, int], httpx.Response | None] = lambda r, n: None
        self.tg_calls = 0
        self.ka_requests: list[httpx.Request] = []
        self.image_requests: list[str] = []
        # --- channels with a linked discussion group (comments mode) ---
        self.clock: FakeClock | None = None  # a long poll without updates advances it
        self.chats: dict[int | str, dict[str, Any]] = {}  # getChat answers; default: private
        self.chat_errors: dict[int | str, tuple[int, str]] = {}  # getChat failures
        self.channels: dict[int, int] = {}  # channel id -> linked discussion chat id
        self.forward_delay_polls = 0  # that many getUpdates calls return nothing first
        self.forwards: dict[tuple[int, int], int] = {}  # (channel, post id) -> forward id
        self.queries: list[TgRequest] = []  # getChat / getUpdates requests (not in `sent`)
        self.last_offset = 0
        self._polls = 0
        self._next_id: dict[int, int] = {}
        self._updates: list[tuple[int, dict[str, Any]]] = []  # (visible from poll no., update)
        self._update_id = 100
        self.client = httpx.Client(transport=httpx.MockTransport(self._handle))

    # configuration helpers
    def set_search(self, *items: Item, page: int = 1) -> None:
        self.search_pages[page] = search_page(list(items))

    def add_listing(self, name: str, page: str | None = None) -> None:
        self.listings[listing_id(name)] = page if page is not None else listing_html(name)

    @property
    def sent(self) -> list[TgRequest]:
        return self.tg

    def sent_to_admin(self) -> list[TgRequest]:
        return [r for r in self.tg if str(r.chat_id) == str(ADMIN)]

    def add_channel(self, channel_id: int, discussion_id: int) -> None:
        self.channels[channel_id] = discussion_id
        self.chats[channel_id] = {
            "id": channel_id, "type": "channel", "linked_chat_id": discussion_id,
        }
        self.chats[discussion_id] = {"id": discussion_id, "type": "supergroup"}

    def release_forwards(self) -> None:
        """Make forwards that are still being held back visible to the next getUpdates."""
        self._updates = [(0, u) for _, u in self._updates]

    def _new_id(self, chat: int) -> int:
        self._next_id[chat] = self._next_id.get(chat, 500) + 1
        return self._next_id[chat]

    def _posted(self, chat_id: int | str, count: int) -> list[dict[str, Any]]:
        """Message ids Telegram would assign; a channel post is auto-forwarded (as an update)."""
        chat = int(chat_id)
        messages = [{"message_id": self._new_id(chat), "chat": {"id": chat}} for _ in range(count)]
        linked = self.channels.get(chat)
        if linked is None:
            return messages
        for m in messages:
            fwd = self._new_id(linked)
            self.forwards[(chat, m["message_id"])] = fwd
            self._update_id += 1
            self._updates.append((self._polls + self.forward_delay_polls + 1, {
                "update_id": self._update_id,
                "message": {
                    "message_id": fwd, "chat": {"id": linked, "type": "supergroup"},
                    "is_automatic_forward": True,
                    "forward_origin": {"type": "channel", "message_id": m["message_id"],
                                       "chat": {"id": chat, "type": "channel"}, "date": 1},
                },
            }))
        return messages

    def _get_updates(self, rec: TgRequest) -> httpx.Response:
        assert rec.json is not None
        self._polls += 1
        offset = rec.json.get("offset", 0)
        self.last_offset = offset
        self._updates = [(v, u) for v, u in self._updates if u["update_id"] >= offset]  # confirmed
        ready = [u for v, u in self._updates if v <= self._polls]
        if not ready and self.clock is not None:
            self.clock.advance(rec.json["timeout"])  # the long poll blocks until it times out
        return httpx.Response(200, json={"ok": True, "result": ready})

    # transport
    def _handle(self, req: httpx.Request) -> httpx.Response:
        host, path = req.url.host, req.url.path
        if host == "api.telegram.org":
            return self._telegram(req)
        if host == "img.kleinanzeigen.de":
            self.image_requests.append(str(req.url))
            return httpx.Response(200, content=b"\xff\xd8JPEG:" + path.encode())
        assert host == "www.kleinanzeigen.de", host
        self.ka_requests.append(req)
        if path == "/s-ort-empfehlungen.json":
            if self.location_status:
                return httpx.Response(self.location_status, text="blocked")
            return httpx.Response(200, text=self.location_json)
        if path.startswith("/s-anzeige/"):
            ad_id = path.rsplit("/", 1)[1].split("-")[0]
            status = self.listing_status.get(ad_id)
            if status:
                return httpx.Response(status, text="error")
            if ad_id not in self.listings:
                return httpx.Response(404, text="not found")
            return httpx.Response(200, text=self.listings[ad_id])
        m = re.search(r"/seite:(\d+)/", path)
        page = int(m.group(1)) if m else 1
        if self.search_status:
            return httpx.Response(self.search_status, text="blocked")
        if self.search_override is not None:
            return httpx.Response(200, text=self.search_override)
        return httpx.Response(
            200, text=self.search_pages.get(page, fixture_text("search_empty.html"))
        )

    def _telegram(self, req: httpx.Request) -> httpx.Response:
        assert req.url.path.startswith(f"/bot{TOKEN}/")
        method = req.url.path.rsplit("/", 1)[1]
        if req.headers["content-type"].startswith("multipart/"):
            fields, files = _parse_multipart(req)
            rec = TgRequest(method, None, fields, files)
        else:
            rec = TgRequest(method, json.loads(req.content))
        self.tg_calls += 1
        scripted = self.tg_script(rec, self.tg_calls)
        if scripted is not None:
            return scripted
        if method in ("getChat", "getUpdates"):
            self.queries.append(rec)
            if method == "getUpdates":
                return self._get_updates(rec)
            assert rec.json is not None
            chat_id = rec.json["chat_id"]
            if chat_id in self.chat_errors:
                code, text = self.chat_errors[chat_id]
                return httpx.Response(code, json={"ok": False, "description": text})
            chat = self.chats.get(chat_id, {"id": chat_id, "type": "private"})
            return httpx.Response(200, json={"ok": True, "result": chat})
        self.tg.append(rec)
        if method == "sendMediaGroup":
            result: Any = self._posted(rec.chat_id, len(rec.media))
        elif method == "sendMessage":
            result = self._posted(rec.chat_id, 1)[0]
        else:
            result = {}
        return httpx.Response(200, json={"ok": True, "result": result})


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_search(**kw: Any) -> Search:
    base: dict[str, Any] = {
        "name": "rad", "term": "rennrad", "radius_km": 10, "chat_id": CHAT,
        "location": "Leipzig", "location_id": 4233,
    }
    base.update(kw)
    if isinstance(base.get("match"), dict):
        base["match"] = make_rule(**base["match"])
    return Search(**base)


def make_rule(**kw: Any) -> MatchRule:
    from ka_crawler.config import PriceRange

    if isinstance(kw.get("regex"), str):
        kw["regex"] = re.compile(kw["regex"], re.IGNORECASE)
    if isinstance(kw.get("price"), dict):
        kw["price"] = PriceRange(**kw["price"])
    for k in ("all", "any", "none"):
        if k in kw:
            kw[k] = tuple(kw[k])
    return MatchRule(**kw)


def make_config(*searches: Search, admin: bool = True) -> Config:
    return Config(tuple(searches), TOKEN, ADMIN if admin else None, CHAT)


@pytest.fixture
def world() -> World:
    return World()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "state.db"


@pytest.fixture
def store(db_path: Path) -> Iterator[Store]:
    s = Store(db_path)
    yield s
    s.close()
