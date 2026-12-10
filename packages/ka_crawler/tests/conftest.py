"""Shared test world: fixtures served through httpx.MockTransport, fake clock, recorder."""

from __future__ import annotations

import html as htmllib
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

import yaml

from ka_crawler.config import (
    Config,
    MatchRule,
    Search,
    parse_kleinanzeigen,
)
from ka_crawler.store import Store
from tgpost.testing import TOKEN, FakeClock, FakeTelegram, TgRequest
from watchconfig import ConfigError, parse_chat_id

FIXTURES = Path(__file__).parent / "fixtures"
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


def photo_url(n: int | str) -> str:
    return f"https://img.kleinanzeigen.de/api/v1/prod-ads/images/aa/photo{n}?rule=$_59.AUTO"


def with_photos(page: str, urls: list[str]) -> str:
    """Replace the gallery of a listing page by exactly these photos."""
    first = page.index('<div class="galleryimage-element')
    last = page.rindex('decoding="async"/>')
    end = page.index("</div>", last) + len("</div>")
    gallery = "".join(
        f'<div class="galleryimage-element"><img src="{u}" data-imgsrc="{u}"/></div>' for u in urls
    )
    return page[:first] + gallery + page[end:]


def with_title(page: str, title: str) -> str:
    return re.sub(
        r'(id="viewad-title"[^>]*>)(.*?)(</h1>)',
        lambda m: m.group(1) + htmllib.escape(title) + m.group(3),
        page, count=1, flags=re.DOTALL,
    )


def with_price(page: str, text: str) -> str:
    return re.sub(
        r'(id="viewad-price">).*?(</h2>)',
        lambda m: m.group(1) + text + m.group(2),
        page, count=1, flags=re.DOTALL,
    )


def with_reserved(page: str, reserved: bool = True) -> str:
    return page.replace("showPausedVeil: false", f"showPausedVeil: {'true' if reserved else 'false'}", 1)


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
    category: int = 217


def item(
    name: str, teaser: str | None = None, top: bool = False, category: int = 217
) -> Item:
    ad_id = listing_id(name)
    return Item(ad_id, f"title {name}", teaser or f"teaser {name}", top, category)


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
        a = _TEMPLATE.replace(_TEMPLATE_HREF, f"/s-anzeige/x/{it.ad_id}-{it.category}-4260")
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
class World(FakeTelegram):
    def __init__(self) -> None:
        super().__init__()
        self.search_pages: dict[int, str] = {1: search_page([])}
        self.search_status: int | None = None  # force status for search requests
        self.search_override: str | None = None  # force body for search requests
        self.listings: dict[str, str] = {}
        self.listing_status: dict[str, int] = {}
        self.listing_redirect: set[str] = set()  # deleted ads: 301 to a category page
        self.location_json = fixture_text("location.json")
        self.location_status: int | None = None
        self.category_tree = fixture_text("category_tree.html")
        self.category_status: int | None = None
        self.ka_requests: list[httpx.Request] = []

    # configuration helpers
    def set_search(self, *items: Item, page: int = 1) -> None:
        self.search_pages[page] = search_page(list(items))

    def add_listing(self, name: str, page: str | None = None) -> None:
        self.listings[listing_id(name)] = page if page is not None else listing_html(name)

    def listing_requests(self) -> list[str]:
        return [r.url.path for r in self.ka_requests if r.url.path.startswith("/s-anzeige/")]

    def sent_to_admin(self) -> list[TgRequest]:
        return [r for r in self.tg if str(r.chat_id) == str(ADMIN)]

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
        if path == "/s-kategorie-baum.html":
            if self.category_status:
                return httpx.Response(self.category_status, text="blocked")
            return httpx.Response(200, text=self.category_tree)
        if path.startswith("/s-fahrraeder/"):  # where deleted ads are redirected to
            return httpx.Response(200, text="<html><body>Fahrräder in Sachsen</body></html>")
        if path.startswith("/s-anzeige/"):
            ad_id = path.rsplit("/", 1)[1].split("-")[0]
            if ad_id in self.listing_redirect:
                return httpx.Response(301, headers={"location": "/s-fahrraeder/sachsen/c217l3799"})
            status = self.listing_status.get(ad_id)
            if status:
                return httpx.Response(status, text="error")
            if ad_id not in self.listings:
                return httpx.Response(404, text="not found")
            return httpx.Response(200, text=self.listings[ad_id])
        if path.startswith("/s-anzeigen/"):  # the real site's answer to a made-up city slug
            return httpx.Response(400, text="bad request")
        m = re.search(r"seite:(\d+)/", path)
        page = int(m.group(1)) if m else 1
        if self.search_status:
            return httpx.Response(self.search_status, text="blocked")
        if self.search_override is not None:
            return httpx.Response(200, text=self.search_override)
        return httpx.Response(
            200, text=self.search_pages.get(page, fixture_text("search_empty.html"))
        )

def parse_config(raw: Any, env: dict[str, str], *, require_token: bool = True) -> Config:
    """The Kleinanzeigen section parsed from the form the tests write: `telegram:` (chats) and
    `searches:`. Only the section is ka_crawler's business; the chats and the token are the
    watcher's (see its tests)."""
    tg = raw.get("telegram") or {}
    chats = {k: parse_chat_id(f"telegram.{k}", tg[k]) if tg.get(k) is not None else None
             for k in ("default_chat_id", "admin_chat_id")}
    return parse_kleinanzeigen(
        {"searches": raw.get("searches")}, bot_token=env.get("TELEGRAM_BOT_TOKEN"), **chats,
    )


def parse_text(text: str, env: dict[str, str]) -> Config:
    """`parse_config` of YAML text."""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(str(exc)) from exc
    return parse_config(raw, env)


def seed_watch(
    db: Path, chat: int | str = 1, admin: int | str | None = None, *, name: str = "x"
) -> Path:
    """A state file as the Admin chat leaves it: the default chat (and the Admin chat) and one
    Kleinanzeigen Watch; what `watcher` starts from. Returns `db`."""
    from watcher.watchstore import WatchStore

    with WatchStore(db) as store:
        store.set_chat_setting("default_chat_id", chat)
        if admin is not None:
            store.set_chat_setting("admin_chat_id", admin)
        store.import_sections({"kleinanzeigen": {"searches": [{
            "name": name, "term": "rennrad", "location": "Leipzig", "radius_km": 10,
            "match": {"all": ["unbenutzt"]},
        }]}})
    return db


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
    from watchconfig import MatchIn, PriceRange

    if isinstance(kw.get("regex"), str):
        kw["regex"] = re.compile(kw["regex"], re.IGNORECASE)
    if isinstance(kw.get("price"), dict):
        kw["price"] = PriceRange(**kw["price"])
    for k in ("all", "any", "none"):
        if k in kw:
            kw[k] = tuple(kw[k])
    for k in ("all_in", "any_in", "none_in", "regex_in"):
        if k in kw:
            kw[k] = MatchIn(kw[k])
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
