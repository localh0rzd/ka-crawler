"""Match rule evaluation (exercised via run_cycle in tests)."""

from __future__ import annotations

from tgpost import bold

from .config import Search
from .models import Listing
from .parser import category_of_url


def match_hits(search: Search, listing: Listing) -> tuple[str, ...]:
    """The Match reason of the listing for the search: what its title and description hit in the
    Match rule."""
    return search.match.hits(listing.title, listing.description, bold)


def matches(search: Search, listing: Listing, *, check_category: bool = True) -> bool:
    if search.private_only and listing.seller_type == "commercial":
        return False
    if (search.price_required and listing.price_amount is None
            and "zu verschenken" not in listing.price_text.lower()):
        return False  # no amount (VB alone, none); given away free counts as a price
    if search.shipping == "shippable" and listing.shipping == "pickup_only":
        return False
    if search.shipping == "pickup_only" and listing.shipping != "pickup_only":
        return False
    if check_category and not search.categories.allows(category_of_url(listing.url)):
        return False
    rule = search.match
    if not rule.matches(listing.title, listing.description):
        return False
    if rule.price is not None and not rule.price.contains(listing.price_amount):
        return False
    return True
