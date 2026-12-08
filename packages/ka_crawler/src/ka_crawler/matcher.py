"""Match rule evaluation (exercised via run_cycle in tests)."""

from __future__ import annotations

from tgpost import bold

from .config import Search
from .models import Listing
from .parser import category_of_url


def match_text(listing: Listing) -> str:
    """The text the Match rule reads: title and description."""
    return f"{listing.title}\n{listing.description}"


def match_hits(search: Search, listing: Listing) -> tuple[str, ...]:
    """The Match reason of the listing for the search: what its text hit in the Match rule."""
    return search.match.hits(match_text(listing), bold)


def matches(search: Search, listing: Listing, *, check_category: bool = True) -> bool:
    if search.private_only and listing.seller_type == "commercial":
        return False
    if search.shipping == "shippable" and listing.shipping == "pickup_only":
        return False
    if search.shipping == "pickup_only" and listing.shipping != "pickup_only":
        return False
    if check_category and not search.categories.allows(category_of_url(listing.url)):
        return False
    rule = search.match
    if not rule.matches(match_text(listing)):
        return False
    if rule.price is not None and not rule.price.contains(listing.price_amount):
        return False
    return True
