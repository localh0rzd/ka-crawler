"""Pending reply prompts of the Admin chat: a question the bot asked ("Send the new term for
'Bike'") whose answer is the user's reply to it.

Kept in memory only, keyed by the prompt's message id; a prompt expires after an hour and does not
survive a restart. Only the listener thread touches them.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .adminchat import AdminContext

TTL = 3600.0  # seconds a prompt waits for its answer

@dataclass
class Prompt:
    message_id: int  # the prompt message in the Admin chat
    on_reply: Callable[[AdminContext, str], None]
    card_id: int | None  # the Menu message the prompt came from: replaced once it is answered
    expires: float


class Prompts:
    def __init__(self, clock: Callable[[], float] = time.monotonic, ttl: float = TTL) -> None:
        self._clock, self._ttl = clock, ttl
        self._pending: dict[int, Prompt] = {}  # in the order they were asked

    def add(
        self, message_id: int, on_reply: Callable[[AdminContext, str], None],
        card_id: int | None = None,
    ) -> Prompt:
        prompt = Prompt(message_id, on_reply, card_id, self._clock() + self._ttl)
        self._pending[message_id] = prompt
        return prompt

    def take(self, message_id: int) -> Prompt | None:
        """Remove and return the live prompt with this message id; None when there is none or
        it has expired."""
        self._drop_expired()
        return self._pending.pop(message_id, None)

    def newest(self) -> Prompt | None:
        self._drop_expired()
        return next(reversed(self._pending.values()), None)

    def pending(self) -> list[Prompt]:
        self._drop_expired()
        return list(self._pending.values())

    def clear(self) -> list[Prompt]:
        """Remove every pending prompt; the ones that were live."""
        self._drop_expired()
        gone = list(self._pending.values())
        self._pending.clear()
        return gone

    def _drop_expired(self) -> None:
        now = self._clock()
        for key in [k for k, p in self._pending.items() if p.expires <= now]:
            del self._pending[key]
