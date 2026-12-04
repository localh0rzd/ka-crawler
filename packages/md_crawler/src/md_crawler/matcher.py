"""Match rule evaluation for a Watch (title only; the description comes with the Thread page)."""

from __future__ import annotations

from .config import Watch
from .models import Thread


def matches(watch: Watch, thread: Thread) -> bool:
    """The Watch's `match` block applied to the Thread title."""
    return watch.match.matches(thread.title)
