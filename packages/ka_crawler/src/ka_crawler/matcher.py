"""Match rule evaluation (exercised via run_cycle in tests)."""

from __future__ import annotations

from .config import Search
from .models import Listing
from .parser import category_of_url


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
    if not rule.matches(f"{listing.title}\n{listing.description}"):
        return False
    if rule.price is not None and not rule.price.contains(listing.price_amount):
        return False
    return True
