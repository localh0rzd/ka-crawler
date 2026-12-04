"""Rule evaluation for a Watch on a list-page Thread (the description comes with the Thread page,
so the `match` block sees the title only for now)."""

from __future__ import annotations

from .config import Watch
from .models import Thread

FREE_PERCENTAGE = 100  # a Voucher worth 100 % off is free


def _is_free(thread: Thread) -> bool:
    if thread.price is not None:
        return thread.price == 0
    return thread.type == "Voucher" and thread.percentage >= FREE_PERCENTAGE


def matches(watch: Watch, thread: Thread) -> bool:
    """Every rule of the Watch applied to the Thread. A Thread lacking the value a rule looks at
    (price, merchant, group) is excluded only by an `include` list or `free_only`."""
    if thread.type.casefold() not in watch.types:
        return False
    if thread.price is not None:
        if watch.price_min is not None and thread.price < watch.price_min:
            return False
        if watch.price_max is not None and thread.price > watch.price_max:
            return False
    if watch.min_temperature is not None and thread.temperature < watch.min_temperature:
        return False
    if not watch.groups.allows(thread.group_url_name):
        return False
    if not watch.merchants.allows(thread.merchant_name):
        return False
    if watch.free_only and not _is_free(thread):
        return False
    if watch.exclude_local and thread.is_local and not thread.is_national:
        return False
    return watch.match.matches(thread.title)
