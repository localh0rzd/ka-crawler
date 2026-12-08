"""Rule evaluation for a Watch on a Thread. Every rule but the text part of `match` needs only
the list-page data (`passes_list_rules`, which includes `match.price`); the text part of `match`
reads title plus full description, which comes from the Thread page (`matches`)."""

from __future__ import annotations

from tgpost import bold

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


def passes_list_rules(watch: Watch, thread: Thread) -> bool:
    """Every rule of the Watch except the text part of `match`, which needs the description. A Thread lacking the
    value a rule looks at (price, merchant, group) is excluded only by an `include` list or
    `free_only`. An Expired Thread (per the list data) never passes, so a cold Thread that is
    re-evaluated and crosses `min_temperature` after it expired is not posted."""
    if thread.is_expired:
        return False
    if thread.kind not in watch.types:
        return False
    if watch.match.price is not None and not watch.match.price.contains(thread.price):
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
    return True


def match_text(thread: Thread, description: str) -> str:
    """The text the Match rule reads: the title plus the full description (the Thread page's,
    not the list teaser)."""
    return f"{thread.title}\n{description}"


def match_rule_passes(watch: Watch, thread: Thread, description: str) -> bool:
    """The text part of `match` alone, over `match_text`."""
    return watch.match.matches(match_text(thread, description))


def match_hits(watch: Watch, thread: Thread, description: str) -> tuple[str, ...]:
    """The Match reason of the Thread for the Watch: what `match_text` hit in the Match rule
    (never the list rules: price, Temperature, groups, merchants, ...)."""
    return watch.match.hits(match_text(thread, description), bold)


def matches(watch: Watch, thread: Thread, description: str) -> bool:
    """Every rule of the Watch applied to the Thread and its full description."""
    return passes_list_rules(watch, thread) and match_rule_passes(watch, thread, description)
