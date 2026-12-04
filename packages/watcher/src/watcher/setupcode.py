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
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I: read aloud from a log


class SetupCodes:
    """The Setup codes that can be redeemed now. Thread-safe."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._codes: dict[str, float] = {}  # code -> expiry on `clock`

    def issue(self) -> str:
        """A new code like `7F3K-92QD`, valid for `CODE_TTL`."""
        code = "-".join("".join(secrets.choice(_ALPHABET) for _ in range(4)) for _ in range(2))
        with self._lock:
            self._codes[code] = self._clock() + CODE_TTL
        return code

    def redeem(self, given: str, chat_id: int) -> bool:
        """True, once, for a code that is valid: it is used up. Anything else changes nothing.
        `chat_id` is the chat that sent it (codes bound to a chat come with per-chat requests)."""
        given = given.strip().upper()
        now = self._clock()
        with self._lock:
            self._codes = {c: exp for c, exp in self._codes.items() if exp > now}
            found: str | None = None
            for code in self._codes:  # no early exit: the time does not tell how much matched
                if hmac.compare_digest(code.encode(), given.encode()):
                    found = code
            if found is None:
                return False
            del self._codes[found]
            return True
