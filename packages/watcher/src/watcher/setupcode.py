"""Setup codes: the one-time codes that let a chat claim the Admin chat (ADR 0003).

Kept in memory only, valid for an hour, single-use. A code is only ever logged, never sent to
Telegram. Codes are drawn from `secrets` and compared in constant time.
"""

from __future__ import annotations

import hmac
import secrets
import threading
import time
from collections.abc import Callable

CODE_TTL = 3600.0  # seconds a code stays valid
REQUEST_WINDOW = 3600.0  # codes requested from chats are rate limited per this many seconds
MAX_CODES_PER_HOUR = 10  # requested codes overall within the window
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I: read aloud from a log


class SetupCodes:
    """The Setup codes that can be redeemed now. Thread-safe."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        # code -> (expiry on `clock`, the one chat it works in; None: any chat)
        self._codes: dict[str, tuple[float, int | None]] = {}
        self._requests: list[tuple[float, int]] = []  # (time, chat) of requested codes

    def issue(self) -> str:
        """A new code like `7F3K-92QD` that works in any chat, valid for `CODE_TTL` (the start's
        code: it is not rate limited)."""
        return self._new(None)

    def issue_for(self, chat_id: int) -> str | None:
        """A new code that works only in `chat_id`, or None when that chat already had one in
        the last hour or `MAX_CODES_PER_HOUR` were requested in the last hour overall."""
        with self._lock:
            now = self._clock()
            self._requests = [(t, c) for t, c in self._requests if t > now - REQUEST_WINDOW]
            if len(self._requests) >= MAX_CODES_PER_HOUR or any(
                    c == chat_id for _, c in self._requests):
                return None
            self._requests.append((now, chat_id))
        return self._new(chat_id)

    def _new(self, chat_id: int | None) -> str:
        code = "-".join("".join(secrets.choice(_ALPHABET) for _ in range(4)) for _ in range(2))
        with self._lock:
            self._codes[code] = (self._clock() + CODE_TTL, chat_id)
        return code

    def redeem(self, given: str, chat_id: int) -> bool:
        """True, once, for a code that is valid in `chat_id` (the chat that sent it): it is used
        up. Anything else, a code bound to another chat too, changes nothing."""
        given = given.strip().upper()
        now = self._clock()
        with self._lock:
            self._codes = {c: v for c, v in self._codes.items() if v[0] > now}
            found: str | None = None
            for code, (_, bound) in self._codes.items():  # no early exit: constant time
                if hmac.compare_digest(code.encode(), given.encode()) and bound in (None, chat_id):
                    found = code
            if found is None:
                return False
            del self._codes[found]
            return True
