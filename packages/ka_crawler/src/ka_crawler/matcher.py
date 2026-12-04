"""Match rule evaluation (exercised via run_cycle in tests)."""

from __future__ import annotations

from .config import Search
from .models import Listing
from .parser import category_of_url


def matches(search: Search, listing: Listing, *, check_category: bool = True) -> bool:
    if search.private_only and listing.seller_type == "commercial":
        return False
    if check_category and not search.categories.allows(category_of_url(listing.url)):
        return False
    rule = search.match
    if not rule.matches(f"{listing.title}\n{listing.description}"):
        return False
    if rule.price is not None and listing.price_amount is not None:
        if rule.price.min is not None and listing.price_amount < rule.price.min:
            return False
        if rule.price.max is not None and listing.price_amount > rule.price.max:
            return False
    return True
