"""A mydealz Thread as read from a list page."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

BASE_URL = "https://www.mydealz.de"


class ThreadType(StrEnum):
    """What kind of Thread it is; the value is the name used in a Watch's `types`."""

    DEAL = "deal"
    VOUCHER = "voucher"
    DISCUSSION = "discussion"

    @classmethod
    def from_text(cls, text: str) -> ThreadType | None:
        """The type for the site's `type` ("Deal", "Voucher", "Discussion") or a config name,
        case-insensitively; None when unknown."""
        try:
            return cls(text.strip().casefold())
        except ValueError:
            return None


@dataclass(frozen=True)
class ImageRef:
    """`mainImage` of a Thread: where its picture lives on static.mydealz.de."""

    path: str
    name: str


@dataclass(frozen=True)
class Thread:
    thread_id: str
    title: str
    title_slug: str
    type: str  # "Deal", "Voucher" or "Discussion"
    price: float | None
    next_best_price: float | None  # the old price
    percentage: float  # discount in percent as given by the site (0: not given)
    shipping_free: bool
    shipping_price: float | None
    temperature: float
    is_hot: bool
    is_expired: bool
    is_gone: bool
    deleted_at: int | None
    published_at: int
    merchant_name: str | None
    group_name: str | None
    group_url_name: str | None
    main_image: ImageRef | None
    voucher_code: str
    is_local: bool
    is_national: bool
    description: str  # the teaser of the list card only
    link: str

    @property
    def kind(self) -> ThreadType | None:
        """`type` as an enum; None for a type this code does not know."""
        return ThreadType.from_text(self.type)
