"""Rule evaluation for a Watch on a list-page Thread (the description comes with the Thread page,
so the `match` block sees the title only for now)."""

from __future__ import annotations

from .config import Watch
from .models import Thread, ThreadType

FREE_PERCENTAGE = 100  # assumption: a Voucher worth 100 % off is free


def _is_free(thread: Thread) -> bool:
    """Free by the Thread's own price or voucher value; a Discussion is never free (its `price`
    is not a price of anything), nor is a Thread of unknown type or without a price."""
    match thread.kind:
        case ThreadType.DEAL:
            return thread.price == 0
        case ThreadType.VOUCHER:
            return thread.price == 0 or (thread.price is None
                                         and thread.percentage >= FREE_PERCENTAGE)
        case _:
            return False


def matches(watch: Watch, thread: Thread) -> bool:
    """Every rule of the Watch applied to the Thread. A Thread lacking the value a rule looks at
    (price, merchant, group) is excluded only by an `include` list or `free_only`."""
    if thread.kind not in watch.types:
        return False
    if not watch.price.contains(thread.price):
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
