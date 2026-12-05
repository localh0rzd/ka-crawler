"""Change notices: the text of the message that tells about a change that matters on a Hearted
item (an edit never notifies). Each Source decides which of its changes count; this is only how
they read."""

from __future__ import annotations

from collections.abc import Sequence

RESERVED = "⏳ Reserviert"
EXPIRED = "❌ Abgelaufen"
AVAILABLE_AGAIN = "✅ wieder verfügbar"
GONE = "❌ Nicht mehr verfügbar"


def price_change(old: str, new: str) -> str:
    """A price that went from `old` to `new` (either direction), as the text shows them."""
    return f"💶 {old} → {new}"


def change_notice(title: str, changes: Sequence[str]) -> str:
    """The notice: the item's title, so it reads on its own, then one line per change."""
    return "\n".join([title, *changes])
