"""Threads as tgpost Posts."""

from __future__ import annotations

from collections.abc import Sequence

from tgpost import ChatUse, Post, PostKey, match_reason_line, strike

from .config import Config
from .models import Thread
from .parser import image_url

SOURCE = "mydealz"  # the Source name in the Post key; a Watch's name is its watch name
EXPIRED_MARKER = "❌ Abgelaufen"  # on its own line in front of the caption of an Expired Thread
GONE_PREFIX = "❌ Gelöscht\n"  # in front of the caption of a deleted Thread
NO_PRICE = "kein Preis"  # a price that a Change notice names when the Thread has none
SURPLUS_TEXT = "–"  # shown by a description chunk that cannot be deleted


def post_key(watch_name: str, thread_id: str) -> PostKey:
    return PostKey(SOURCE, watch_name, thread_id)


def _euro(amount: float) -> str:
    return f"{amount:,.2f}".replace(",", " ").replace(".", ",").replace(" ", ".") + " €"


def price_text(price: float | None) -> str:
    """The price alone, as a Change notice shows it ("" for a Thread without one)."""
    if price is None:
        return ""
    return "Gratis" if price == 0 else _euro(price)


def price_line(thread: Thread) -> str | None:
    """`19,99 € ~~29,99 €~~ -33 %`: the price, the Streichpreis (the Thread's `next_best_price`,
    struck through; 0 means none) and the discount."""
    if thread.price is None:
        return None
    parts = [price_text(thread.price)]
    if thread.next_best_price:
        parts.append(strike(_euro(thread.next_best_price)))
    if thread.percentage:
        parts.append(f"-{thread.percentage:g} %")
    return " ".join(parts)


def shipping_line(thread: Thread) -> str | None:
    if thread.shipping_free:
        return "Versand: kostenlos"
    if thread.shipping_price:
        return f"Versand: {_euro(thread.shipping_price)}"
    return None


def build_post(thread: Thread, description: str, hits: Sequence[str] = ()) -> Post:
    """Main image; caption: title, price, shipping, merchant, temperature, group, voucher code
    (the link follows); the full description is the body (follow-up message, or the comments).
    An Expired Thread's caption starts with the `EXPIRED_MARKER` line. `hits`: what the Thread
    hit in its Watch's Match rule (`match_hits`), shown as the Match reason after the link."""
    details = [
        price_line(thread),
        shipping_line(thread),
        f"Händler: {thread.merchant_name}" if thread.merchant_name else None,
        f"Temperatur: {thread.temperature:.0f}°",
        f"Gruppe: {thread.group_name}" if thread.group_name else None,
        f"Gutscheincode: {thread.voucher_code}" if thread.voucher_code else None,
    ]
    image = image_url(thread)
    return Post(
        photos=(image,) if image else (),
        caption="\n".join([thread.title, *(d for d in details if d)]),
        text=description,
        link=thread.link,
        marker=EXPIRED_MARKER if thread.is_expired else "",
        match_reason=match_reason_line(hits),
    )


def chat_uses(config: Config) -> list[ChatUse]:
    """Every chat the config names, for the startup check."""
    return [ChatUse(w.chat_id, f"chat_id of watch '{w.name}'", True) for w in config.watches]
