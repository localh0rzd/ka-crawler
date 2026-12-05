"""Plain data types shared across modules."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

BASE_URL = "https://www.kleinanzeigen.de"


@dataclass(frozen=True)
class Category:
    """A node of Kleinanzeigen's two-level category tree (`parent` is None at the top)."""

    id: int
    name: str
    parent: int | None


@dataclass(frozen=True)
class ListingStub:
    """A listing as seen on a search results page."""

    ad_id: str
    url: str
    title: str
    teaser: str
    is_top: bool


@dataclass(frozen=True)
class SearchPage:
    stubs: list[ListingStub]
    no_results: bool


@dataclass(frozen=True)
class Listing:
    """A fully parsed listing page."""

    ad_id: str
    url: str
    title: str
    price_amount: float | None
    price_text: str
    negotiable: bool
    seller_type: Literal["private", "commercial"]
    location: str
    description: str
    shipping: Literal["shippable", "pickup_only"] | None = None  # None: the page shows no marker
    reserved: bool = False  # the page shows "Reserviert" before the title (showPausedVeil)
    photo_urls: list[str] = field(default_factory=list)
