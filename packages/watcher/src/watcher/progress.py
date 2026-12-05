"""The status message of a "Post current matches" request: one message of the Admin chat per
Watch, edited in place as the Source works through the request (ticket 10)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from tgpost import PostSender

from .source import StatusMessage

log = logging.getLogger(__name__)

EDIT_INTERVAL = 3.0  # seconds between two edits of one status message, but for phase changes

SUPERSEDED = "↪ superseded by a newer request below"
REASON_LIMIT = 120  # a reason is a log line, not a paragraph


def waiting_text(watch: str) -> str:
    return f"⏳ '{watch}': waiting for the next cycle…"


@dataclass
class _Entry:
    target: StatusMessage
    phase: str = "waiting"
    text: str = ""
    edited_at: float = float("-inf")  # the clock reading of the last edit attempt


class PostCurrentStatus:
    """Keeps the status message of each Watch whose "Post current matches" is pending and edits
    it as the cycle reports progress (implements `tgpost.PostCurrentProgress`).

    It belongs to the Source, not to one run of its thread: a request that is still pending when
    the thread restarts keeps its message, and the next session `bind`s the new bot view and clock.
    Edits are throttled to one per `interval` seconds per message, except that a change of phase
    (waiting, reading, checking, interrupted) and the end of a pass are always edited at once.
    A failed edit (the message was deleted, Telegram is down) is logged and forgotten; it never
    reaches the cycle. A message that is gone is not edited again. Only used from the Source's
    thread."""

    def __init__(self, interval: float = EDIT_INTERVAL) -> None:
        self._telegram: PostSender | None = None
        self._clock: Callable[[], float] = time.monotonic
        self._interval = interval
        self._entries: dict[str, _Entry] = {}

    def bind(self, telegram: PostSender, clock: Callable[[], float]) -> None:
        """The Telegram view and clock of the session that is running now."""
        self._telegram, self._clock = telegram, clock

    # ---- which message belongs to which Watch -----------------------------------------------
    def request(self, watch: str, status: StatusMessage | None) -> None:
        """A request arrived. The newest message wins: an older one of the same Watch is
        edited to say so (best effort). Without a message there is nothing to show."""
        if status is None:
            return
        old = self._entries.get(watch)
        if old is not None and old.target != status:
            self._edit_now(old, SUPERSEDED)
        self._entries[watch] = _Entry(status)

    def move(self, old: str, new: str | None) -> None:
        """The Watch was renamed to `new`, or removed (None): its message follows or goes."""
        entry = self._entries.pop(old, None)
        if entry is not None and new is not None:
            self._entries[new] = entry

    def pending(self, watch: str) -> bool:
        return watch in self._entries

    # ---- tgpost.PostCurrentProgress ---------------------------------------------------------
    def reading(self, watch: str, page: int | None = None, pages: int | None = None) -> None:
        where = f" ({page}/{pages})" if page is not None and pages is not None else ""
        self._show(watch, "reading", f"⏳ '{watch}': reading result pages{where}…")

    def checking(self, watch: str, done: int, total: int, posted: int) -> None:
        self._show(watch, "checking",
                   f"⏳ '{watch}': checking listings {done}/{total} · {posted} posted")

    def finished(self, watch: str, checked: int, posted: int) -> None:
        if checked == 0:
            text = f"✅ '{watch}': done — nothing is online, nothing to post."
        else:
            text = (f"✅ '{watch}': done — {checked} checked, "
                    f"{posted if posted else 'none'} posted.")
        self._show(watch, "finished", text, final=True)

    def interrupted(
        self, watch: str, done: int, total: int | None, posted: int, reason: str | None
    ) -> None:
        how = ("while reading the result pages" if total is None
               else f"after {done}/{total} · {posted} posted")
        why = f" ({reason[:REASON_LIMIT]})" if reason else ""
        self._show(watch, "interrupted",
                   f"⚠️ '{watch}': interrupted {how}{why}; it continues at the next cycle.",
                   final=True, keep=True)

    # ---- internals ----------------------------------------------------------------------------
    def _show(self, watch: str, phase: str, text: str, *, final: bool = False,
              keep: bool = False) -> None:
        entry = self._entries.get(watch)
        if entry is None:
            return
        if final:
            if not keep:
                del self._entries[watch]
            self._edit_now(entry, text)
            entry.phase = phase
            return
        now = self._clock()
        if entry.phase == phase and now - entry.edited_at < self._interval:
            return
        entry.phase = phase
        self._edit_now(entry, text)

    def _edit_now(self, entry: _Entry, text: str) -> None:
        if text == entry.text:
            return
        if self._telegram is None:
            return
        entry.text, entry.edited_at = text, self._clock()
        try:
            gone = not self._telegram.edit_message_text(
                entry.target.chat_id, entry.target.message_id, text)
        except Exception:  # noqa: BLE001 - a status message must never break the cycle
            log.warning("could not edit the status message %s", entry.target, exc_info=True)
            return
        if gone:
            log.info("status message %s is gone; not edited again", entry.target)
            for watch, kept in list(self._entries.items()):
                if kept is entry:
                    del self._entries[watch]
