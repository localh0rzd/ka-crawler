"""Pending reply prompts of the Admin chat: a question the bot asked ("Send the new term for
'Bike'") whose answer is the user's reply to it.

Kept in memory only, keyed by the prompt's message id; a prompt expires after an hour and does not
survive a restart. Only the listener thread touches them.

This is also the state of the Menu that every `AdminContext` shares: what each Menu message
shows (`shown`) and `live`, the one live Menu message of the Admin chat. A Menu screen sent as a
new message becomes the live one and retires the previous live message (see `AdminContext.say`).
`chat_list` holds the messages of the current chat list (`/chats`, Menu [Chats]); the next list or
Menu message retires them (see `AdminContext.retire_chat_list`).
An expired prompt is not only forgotten: it is kept for `sweep_expired`, so the Dispatcher can
delete its message.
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
    screen: str | None = None  # what that message showed when the prompt was asked


class Prompts:
    def __init__(self, clock: Callable[[], float] = time.monotonic, ttl: float = TTL) -> None:
        self._clock, self._ttl = clock, ttl
        self._pending: dict[int, Prompt] = {}  # in the order they were asked
        self._screens: dict[int, str] = {}  # Menu message -> the screen it shows (newest 500)
        self._expired: list[Prompt] = []  # dropped for their age, their messages not deleted yet
        self.live: int | None = None  # the live Menu message of the Admin chat
        self.chat_list: list[int] = []  # the messages of the current `/chats` list, in order

    def add(
        self, message_id: int, on_reply: Callable[[AdminContext, str], None],
        card_id: int | None = None,
    ) -> Prompt:
        screen = self._screens.get(card_id) if card_id is not None else None
        prompt = Prompt(message_id, on_reply, card_id, self._clock() + self._ttl, screen)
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

    def shown(self, message_id: int, screen: str | None) -> list[Prompt]:
        """Note that the Menu message now shows `screen`. The prompts asked from it under another
        screen are dropped and returned: the user left that screen without answering."""
        if screen is None:
            return []
        self._screens.pop(message_id, None)
        self._screens[message_id] = screen
        while len(self._screens) > 500:
            del self._screens[next(iter(self._screens))]
        self._drop_expired()
        gone = [p for p in self._pending.values()
                if p.card_id == message_id and p.screen is not None and p.screen != screen]
        for prompt in gone:
            del self._pending[prompt.message_id]
        return gone

    def drop_card(self, card_id: int) -> list[Prompt]:
        """Remove the prompts asked from this Menu message (it is gone, or asks again)."""
        self._drop_expired()
        gone = [p for p in self._pending.values() if p.card_id == card_id]
        for prompt in gone:
            del self._pending[prompt.message_id]
        return gone

    def clear(self) -> list[Prompt]:
        """Remove every pending prompt; the ones that were live."""
        self._drop_expired()
        gone = list(self._pending.values())
        self._pending.clear()
        return gone

    def sweep_expired(self) -> list[Prompt]:
        """The prompts that expired since the last sweep (they are gone from the pending ones):
        the caller deletes their messages."""
        self._drop_expired()
        gone, self._expired = self._expired, []
        return gone

    def _drop_expired(self) -> None:
        now = self._clock()
        for key in [k for k, p in self._pending.items() if p.expires <= now]:
            self._expired.append(self._pending.pop(key))
