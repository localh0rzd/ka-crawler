"""Kleinanzeigen listings as tgpost Posts, and the texts ka-crawler gives tgpost to show."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import httpx
from tgpost import ChatUse, Post, PostKey, Poster

from .client import KaClient
from .config import Config
from .models import Listing

if TYPE_CHECKING:
    from .store import Store

SOURCE = "kleinanzeigen"  # the Source name in the Post key; a search's name is its watch name
GONE_PREFIX = "❌ Nicht mehr verfügbar\n"
RESERVED_PREFIX = "⏳ Reserviert\n"
FILTER_MISMATCH_TEXT = "❌ Passt nicht mehr zum Filter"  # shown by a message that cannot be deleted
SURPLUS_TEXT = "–"  # shown by a description chunk that cannot be deleted


def post_key(search_name: str, ad_id: str) -> PostKey:
    return PostKey(SOURCE, search_name, ad_id)


def build_post(listing: Listing, url: str) -> Post:
    """Title, price and location as the caption (the link follows), the description as text.
    A reserved listing's caption starts with RESERVED_PREFIX."""
    caption = "\n".join([listing.title, listing.price_text or "kein Preis", listing.location])
    return Post(
        photos=tuple(listing.photo_urls),
        caption=(RESERVED_PREFIX if listing.reserved else "") + caption,
        text=listing.description,
        link=url,
    )


def photo_download_url(photo_url: str) -> str:
    """The image to fetch for a listing photo URL (the page links an `.AUTO` rendition)."""
    return photo_url.replace(".AUTO", ".JPG")


def make_poster(
    http: httpx.Client, token: str, sleep: Callable[[float], None], ka: KaClient,
    clock: Callable[[], float], store: Store,
) -> Poster:
    """The Telegram poster of a ka-crawler process: photos come through the Kleinanzeigen
    client, and a heart on a Post makes its listing watched."""
    return Poster(
        http, token, sleep, clock, store.posts,
        download=lambda url: ka.download(photo_download_url(url)),
        on_hearted=store.on_hearted,
    )


def chat_uses(config: Config) -> list[ChatUse]:
    """Every chat the config names, for the startup check."""
    named: list[tuple[int | str | None, str, bool]] = [
        (config.default_chat_id, "default_chat_id", True),
        *((x.chat_id, f"chat_id of Watch '{x.name}'", True) for x in config.searches),
        (config.admin_chat_id, "admin_chat_id", False),
    ]
    return [ChatUse(chat_id, label, target) for chat_id, label, target in named if chat_id is not None]
