"""Read Threads from the JSON mydealz embeds in its list pages.

Every Thread of a list page is a `data-vue3` attribute holding
`{"name": "ThreadMainListItemNormalizer", "props": {"thread": {...}}}`.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from .models import BASE_URL, ImageRef, Thread, thread_page_url

log = logging.getLogger(__name__)

STATE_MARKER = "window.__INITIAL_STATE__ ="
PARAGRAPH_TAGS = "p, ul, ol, h1, h2, h3, h4, h5, h6, blockquote"  # blank line around
LINE_TAGS = "li, div, tr"  # line break after
THREAD_COMPONENT = "ThreadMainListItemNormalizer"
IMAGE_SIZE = "1024x1024"
ELLIPSIS = "\u2026"
LINK_DATA = ("data-c-link", "data-cloak-link")  # buttons that carry their target as JSON


class ParseError(Exception):
    """A Thread's JSON does not have the expected shape."""


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _image(value: Any) -> ImageRef | None:
    img = _mapping(value)
    if not (img.get("path") and img.get("name")):
        return None
    return ImageRef(str(img["path"]), str(img["name"]))


def _main_group(raw: dict[str, Any]) -> dict[str, Any]:
    """The Thread's main group: `mainGroup` on a list page; on a Thread page, which has no such
    key, the entry of `groups` marked `isDefault`."""
    main = _mapping(raw.get("mainGroup"))
    if main:
        return main
    groups = raw.get("groups")
    for entry in groups if isinstance(groups, list) else ():
        if isinstance(entry, dict) and entry.get("isDefault"):
            return entry
    return {}


def _thread(raw: dict[str, Any]) -> Thread:
    try:
        shipping = _mapping(raw.get("shipping"))
        merchant = _mapping(raw.get("merchant"))
        group = _main_group(raw)
        deleted_at = raw.get("deletedAt")
        return Thread(
            thread_id=str(raw["threadId"]),
            title=str(raw["title"]),
            title_slug=str(raw.get("titleSlug") or ""),
            type=str(raw.get("type") or ""),
            price=_number(raw.get("price")),
            next_best_price=_number(raw.get("nextBestPrice")),
            percentage=_number(raw.get("percentage")) or 0.0,
            shipping_free=bool(shipping.get("isFree")),
            shipping_price=_number(shipping.get("price")),
            temperature=_number(raw.get("temperature")) or 0.0,
            is_hot=bool(raw.get("isHot")),
            is_expired=bool(raw.get("isExpired")),
            is_gone=bool(raw.get("isGone")),
            deleted_at=int(deleted_at) if isinstance(deleted_at, int | float) else None,
            published_at=int(raw.get("publishedAt") or 0),
            merchant_name=str(merchant["merchantName"]) if merchant.get("merchantName") else None,
            group_name=str(group["threadGroupName"]) if group.get("threadGroupName") else None,
            group_url_name=(
                str(group["threadGroupUrlName"]) if group.get("threadGroupUrlName") else None
            ),
            main_image=_image(raw.get("mainImage")),
            voucher_code=str(raw.get("voucherCode") or ""),
            is_local=bool(raw.get("isLocal")),
            is_national=bool(_mapping(raw.get("selectedLocations")).get("isNational")),
            description=str(raw.get("listCardDescription") or ""),
            link=thread_page_url(str(raw["threadId"]), str(raw.get("titleSlug") or "")),
        )
    except KeyError as exc:
        raise ParseError(f"Thread JSON without {exc}") from exc


def parse_threads(html: str) -> list[Thread]:
    """The Threads of a list page, in page order (newest first). A page without any gives
    an empty list; an element that is not valid JSON is skipped with a warning."""
    threads: list[Thread] = []
    for node in LexborHTMLParser(html).css("[data-vue3]"):
        payload = node.attributes.get("data-vue3") or ""
        if THREAD_COMPONENT not in payload:
            continue
        try:
            data = json.loads(payload)
            if data.get("name") != THREAD_COMPONENT:
                continue
            threads.append(_thread(data["props"]["thread"]))
        except (ValueError, KeyError, TypeError, ParseError) as exc:
            log.warning("skipping a Thread that could not be read: %s", exc)
    return threads


def image_url(thread: Thread) -> str | None:
    """The picture of a Thread, or None when it has none."""
    img = thread.main_image
    if img is None:
        return None
    # always `.jpg`, whatever the Thread's own `ext` (e.g. "raw"): the resized image is a JPEG
    return f"https://static.mydealz.de/{img.path}/{img.name}/re/{IMAGE_SIZE}/qt/60/{img.name}.jpg"


def _link_target(node: Any) -> str | None:
    """Where a link of a description leads: an anchor's `href` (relative ones against the site),
    or for a button (`data-c-link` / `data-cloak-link`, `{"path": " visit threaddesc 1 2"}`) the
    site URL its path words make (`/visit/threaddesc/1/2`). None when it has no target."""
    href = node.attributes.get("href")
    if href:
        url = urljoin(BASE_URL + "/", href.strip())
        return url if url.startswith(("http://", "https://")) else None
    for name in LINK_DATA:
        raw = node.attributes.get(name)
        if not raw:
            continue
        try:
            path = _mapping(json.loads(raw)).get("path")
        except ValueError:
            return None
        words = str(path or "").split()
        return f"{BASE_URL}/{'/'.join(words)}" if words else None
    return None


def html_to_text_links(fragment: str) -> tuple[str, tuple[str, ...]]:
    """Plain text of a description's HTML, and the link targets in it that stand for an
    ellipsized text. `<br>` and block elements (paragraphs, list items, ...) become line breaks,
    other tags are dropped, entities are unescaped, runs of blank lines shrink to one and every
    line is trimmed. A link whose text is ellipsized (contains `…`, e.g. `store.steampowered.com/app…00/`)
    is replaced by its target URL, which is also returned (once, in order of appearance): where it
    finally leads is for the caller to find out (no HTTP here). Other links keep their text."""
    tree = LexborHTMLParser(f"<body>{fragment}</body>")
    links: list[str] = []
    for link in tree.css("a, button"):
        target = _link_target(link)
        if target is not None and ELLIPSIS in link.text():
            link.replace_with(target)
            if target not in links:
                links.append(target)
    for br in tree.css("br"):
        br.replace_with("\n")
    for block in tree.css(PARAGRAPH_TAGS):
        block.insert_before("\n")
        block.insert_after("\n")
    for block in tree.css(LINE_TAGS):
        block.insert_after("\n")
    raw = (tree.body.text(strip=False) if tree.body is not None else "").replace("\xa0", " ")
    lines = [line.strip() for line in raw.replace("\r", "").split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return text, tuple(links)


def html_to_text(fragment: str) -> str:
    """Plain text of a description's HTML (see `html_to_text_links`; ellipsized links show their
    target URL)."""
    return html_to_text_links(fragment)[0]


def _thread_state(html: str) -> dict[str, Any]:
    """`threadDetail` of a Thread page's `window.__INITIAL_STATE__`: the Thread's own data, with
    the description under `threadDetails`. Raises ParseError when the page has no such state."""
    start = html.find(STATE_MARKER)
    if start < 0:
        raise ParseError("Thread page without window.__INITIAL_STATE__")
    try:
        state, _ = json.JSONDecoder().raw_decode(html[start + len(STATE_MARKER):].lstrip())
        detail = state["threadDetail"]
        _ = detail["threadDetails"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ParseError(f"Thread page state without threadDetail.threadDetails: {exc!r}") from exc
    if not isinstance(detail, dict):
        raise ParseError("Thread page state: threadDetail is not an object")
    return detail


def _description(detail: dict[str, Any]) -> tuple[str, tuple[str, ...]]:
    return html_to_text_links(
        str(_mapping(detail["threadDetails"]).get("preparedHtmlDescription") or ""))


def parse_description(html: str) -> str:
    """The full description of a Thread page as plain text (empty when the Thread has none).

    It is the HTML in `window.__INITIAL_STATE__.threadDetail.threadDetails.preparedHtmlDescription`.
    Ellipsized links show their target URL (see `html_to_text_links`).
    Raises ParseError when the page has no such state (a layout change, a challenge page)."""
    return _description(_thread_state(html))[0]


def parse_description_links(html: str) -> tuple[str, tuple[str, ...]]:
    """Like `parse_description`, with the link targets that stand in the text for an ellipsized
    link text (to resolve to where they finally lead)."""
    return _description(_thread_state(html))


def parse_thread_page(html: str) -> tuple[Thread, str]:
    """The fresh Thread (same fields as on a list page: title, price, temperature, expiry, voucher
    code, image) and its description, from a Thread page. Raises ParseError when the page has no
    Thread state, or one that does not read as a Thread (a deleted Thread's page has none)."""
    detail = _thread_state(html)
    return _thread(detail), _description(detail)[0]
