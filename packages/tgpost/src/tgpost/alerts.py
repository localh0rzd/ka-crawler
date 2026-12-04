"""Admin warnings and back-off timing shared by every Source."""

from __future__ import annotations

import logging
from collections.abc import Callable, MutableMapping

from .poster import PostSender
from .telegram import TelegramError

log = logging.getLogger(__name__)

WARNING_INTERVAL = 3600.0  # at most one warning per kind per hour
BACKOFF_BASE = 300.0
BACKOFF_MAX = 6 * 3600.0


def backoff_delay(failures: int, base: float = BACKOFF_BASE, cap: float = BACKOFF_MAX) -> float:
    """Exponential back-off: `base` after the first failure, doubling, never above `cap`."""
    return float(min(base * 2 ** (failures - 1), cap))


class AdminWarner:
    """Sends a warning to the admin chat, at most once per hour per `kind`.

    `last` is the caller's record of when each kind was last warned (a Source keeps it across
    cycles, so it is per Source). A dry run prints the warning through `out` instead. A failed
    send is not recorded, so it does not silence the warning for an hour.
    """

    def __init__(
        self,
        poster: PostSender | None,
        admin_chat_id: int | str | None,
        clock: Callable[[], float],
        last: MutableMapping[str, float],
        *,
        dry_run: bool = False,
        out: Callable[[str], None] = print,
    ) -> None:
        self._poster, self._admin, self._clock = poster, admin_chat_id, clock
        self._last, self._dry_run, self._out = last, dry_run, out

    def warn(self, kind: str, text: str) -> None:
        now = self._clock()
        last = self._last.get(kind)
        if last is not None and now - last < WARNING_INTERVAL:
            return
        if self._dry_run:
            self._last[kind] = now
            self._out(f"WARNING: {text}")
            return
        if self._poster is None or self._admin is None:
            self._last[kind] = now
            log.warning("no admin chat configured; warning not sent: %s", text)
            return
        try:
            self._poster.send_warning(self._admin, text)
        except TelegramError as exc:
            log.error("could not send admin warning: %s", exc)
            return
        self._last[kind] = now
