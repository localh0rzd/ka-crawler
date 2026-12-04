"""Read Threads from the JSON mydealz embeds in its list pages.

Every Thread of a list page is a `data-vue3` attribute holding
`{"name": "ThreadMainListItemNormalizer", "props": {"thread": {...}}}`.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from selectolax.lexbor import LexborHTMLParser

from .models import BASE_URL, ImageRef, Thread

log = logging.getLogger(__name__)

THREAD_COMPONENT = "ThreadMainListItemNormalizer"
IMAGE_SIZE = "1024x1024"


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


def _thread(raw: dict[str, Any]) -> Thread:
    try:
        shipping = _mapping(raw.get("shipping"))
        merchant = _mapping(raw.get("merchant"))
        group = _mapping(raw.get("mainGroup"))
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
            link=str(raw.get("shareableLink") or f"{BASE_URL}/share-deal/{raw['threadId']}"),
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
