"""A mydealz Thread as read from a list page."""

from __future__ import annotations

from dataclasses import dataclass

BASE_URL = "https://www.mydealz.de"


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
