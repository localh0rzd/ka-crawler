"""Match rule evaluation for a Watch (title only; the description comes with the Thread page)."""

from __future__ import annotations

from .config import Watch
from .models import Thread


def matches(watch: Watch, thread: Thread) -> bool:
    """The `match` block with the semantics Kleinanzeigen uses: `all` terms must all appear,
    `any` needs at least one, `none` must not appear (case-insensitive substrings), and
    `regex` (compiled case-insensitively) must find something."""
    rule = watch.match
    text = thread.title
    haystack = text.casefold()
    if any(term.casefold() not in haystack for term in rule.all):
        return False
    if rule.any and not any(term.casefold() in haystack for term in rule.any):
        return False
    if any(term.casefold() in haystack for term in rule.none):
        return False
    return rule.regex is None or rule.regex.search(text) is not None
