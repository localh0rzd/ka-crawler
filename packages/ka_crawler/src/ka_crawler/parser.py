"""Pure parsing functions: Kleinanzeigen HTML -> data types."""

from __future__ import annotations

import html
import re
from typing import Literal
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser, LexborNode

from .models import BASE_URL, Category, Listing, ListingStub, SearchPage

_NO_RESULTS_RE = re.compile(r"keine\s+ergebnisse", re.IGNORECASE)
_TOP_RE = re.compile(
    r"&quot;id&quot;:\[0,(\d+)\](?:(?!&quot;id&quot;).)*?&quot;topAd&quot;:\[0,(true|false)\]",
    re.DOTALL,
)
_SELLER_RE = re.compile(r'"ad_seller_type":"(\w+)"')
_AD_ID_RE = re.compile(r"/(\d+)-\d+-\d+(?:[/?#]|$)")
_URL_CATEGORY_RE = re.compile(r"/\d+-(\d+)-\d+(?:[/?#]|$)")
_TRACKING_AD_ID_RE = re.compile(r'"adid":"(\d+)"')
_SHIPPING_MARKERS: dict[str, Literal["shippable", "pickup_only"]] = {
    "Versand möglich": "shippable",
    "Nur Abholung": "pickup_only",
}
_RESERVED_RE = re.compile(r"showPausedVeil\s*:\s*true")
_PRICE_RE = re.compile(r"(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{1,2}))?")


class ParseError(ValueError):
    """The page did not have the expected structure."""


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def parse_search_page(page_html: str) -> SearchPage:
    tree = LexborHTMLParser(page_html)
    top_ids = {m.group(1) for m in _TOP_RE.finditer(page_html) if m.group(2) == "true"}
    stubs: list[ListingStub] = []
    seen: set[str] = set()
    for article in tree.css("article[data-adid][data-href]"):
        ad_id = article.attributes.get("data-adid") or ""
        href = article.attributes.get("data-href") or ""
        if not ad_id or not href or ad_id in seen:
            continue
        seen.add(ad_id)
        title_node = article.css_first("h3")
        teaser = ""
        if title_node is not None and title_node.parent is not None:
            p = title_node.parent.css_first("p")
            teaser = _clean(p.text()) if p is not None else ""
        stubs.append(
            ListingStub(
                ad_id=ad_id,
                url=urljoin(BASE_URL, href),
                title=_clean(title_node.text()) if title_node is not None else "",
                teaser=teaser,
                is_top=ad_id in top_ids,
            )
        )
    body = tree.body
    no_results = not stubs and body is not None and bool(_NO_RESULTS_RE.search(body.text()))
    return SearchPage(stubs=stubs, no_results=no_results)


def category_of_url(url: str) -> int | None:
    """The leaf category id in a listing URL (`/<adid>-<categoryid>-<locationid>`), if any."""
    m = _URL_CATEGORY_RE.search(url)
    return int(m.group(1)) if m is not None else None


def parse_category_tree(page_html: str) -> dict[int, Category]:
    """The `/s-kategorie-baum.html` fragment: `<li><a data-val=ID>name</a><ul><li>...` ."""
    tree = LexborHTMLParser(page_html)
    categories: dict[int, Category] = {}
    for a in tree.css("li > a[data-val]"):
        value = (a.attributes.get("data-val") or "").strip()
        if not value.isdigit():
            continue
        parent: int | None = None
        li = a.parent
        outer = li.parent.parent if li is not None and li.parent is not None else None
        if outer is not None and outer.tag == "li":
            parent_a = outer.css_first("a[data-val]")
            parent_value = parent_a.attributes.get("data-val") if parent_a is not None else None
            if parent_value and parent_value.strip().isdigit():
                parent = int(parent_value)
        categories[int(value)] = Category(int(value), _clean(a.text()), parent)
    if not categories:
        raise ParseError("category tree page has no categories")
    return categories


def _text_with_newlines(node: LexborNode) -> str:
    for br in node.css("br"):
        br.replace_with("\n")
    raw = node.text(strip=False)
    lines = [line.strip() for line in raw.replace("\r", "").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def parse_price(text: str) -> tuple[float | None, bool]:
    """Return (numeric amount or None, negotiable flag) for a raw price text."""
    negotiable = bool(re.search(r"\bVB\b", text))
    m = _PRICE_RE.search(text)
    if m is None or "€" not in text:
        return None, negotiable
    whole = m.group(1).replace(".", "")
    frac = m.group(2) or "0"
    return float(f"{whole}.{frac}"), negotiable


def parse_listing_page(page_html: str) -> Listing:
    tree = LexborHTMLParser(page_html)
    desc_node = tree.css_first("#viewad-description-text")
    title_node = tree.css_first("#viewad-title")
    if desc_node is None or title_node is None:
        raise ParseError("listing page has no title/description")
    canonical = tree.css_first('link[rel="canonical"]')
    url = (canonical.attributes.get("href") if canonical is not None else None) or ""
    m = _AD_ID_RE.search(url) or _TRACKING_AD_ID_RE.search(page_html)
    if m is None:
        raise ParseError("listing page has no ad id")
    price_node = tree.css_first("#viewad-price")
    price_text = _clean(price_node.text()) if price_node is not None else ""
    amount, negotiable = parse_price(price_text)
    seller = _SELLER_RE.search(page_html)
    seller_type: Literal["private", "commercial"] = "commercial" if seller is not None and seller.group(1) == "Trade" else "private"
    shipping_node = tree.css_first(".boxedarticle--details--shipping")
    shipping = _SHIPPING_MARKERS.get(_clean(shipping_node.text())) if shipping_node else None
    loc_node = tree.css_first("#viewad-locality")
    photos: list[str] = []
    for img in tree.css(".galleryimage-element img"):
        src = img.attributes.get("data-imgsrc") or img.attributes.get("src")
        photo = html.unescape(src) if src else ""
        if photo and photo not in photos:
            photos.append(photo)
    return Listing(
        ad_id=m.group(1),
        url=url,
        title=_clean(title_node.text()),
        price_amount=amount,
        price_text=price_text,
        negotiable=negotiable,
        seller_type=seller_type,
        location=_clean(loc_node.text()) if loc_node is not None else "",
        description=_text_with_newlines(desc_node),
        shipping=shipping,
        reserved=_RESERVED_RE.search(page_html) is not None,
        photo_urls=photos,
    )


_CHALLENGE_MARKERS = ("captcha", "ich bin kein roboter", "access denied", "are you a human")


def looks_like_challenge(page_html: str) -> bool:
    """True if the page looks like a captcha / bot-protection interstitial.

    A challenge marker alone is not enough (a listing may talk about captchas): the page
    must also lack normal content, i.e. a listing body, result list or no-results message.
    """
    low = page_html.lower()
    if not any(marker in low for marker in _CHALLENGE_MARKERS):
        return False
    tree = LexborHTMLParser(page_html)
    if tree.css_first("#viewad-description-text") is not None:
        return False
    if tree.css_first("article[data-adid]") is not None:
        return False
    body = tree.body
    return not (body is not None and _NO_RESULTS_RE.search(body.text()))
