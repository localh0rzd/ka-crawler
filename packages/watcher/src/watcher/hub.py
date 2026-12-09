"""The Orchestrator's single owner of the Telegram bot.

One `Poster` serves every Source. All calls go through one lock, so the 2 s send pacing, the
getUpdates offset and the Message map writes of the Poster are shared by all Sources, and
only one request is in flight at a time. A Source gets a `SourceTelegram` view that takes the
lock per call; callbacks (the `on_progress` of `send_post`) run in the calling Source's thread,
holding the lock.

Keeping the Admin chat responsive. The lock is held only while a Telegram request (or Poster
bookkeeping) is in progress, never while idle:

* The Poster's `sleep` (the 2 s send gap, retry back-offs) and its photo `download` are routed
  through the hub, which releases the lock for their duration and takes it again afterwards.
  The Poster re-checks the send gap after waking (another Source may have sent meanwhile), and
  checks it and sends without releasing in between, so the gap between channel Posts holds across
  all Sources. The Poster and its PostStore connection are only touched with the lock held; a
  released thread touches nothing but its own locals. Every Poster call is self-contained
  (progress is saved after each confirmed request), so another call interleaving at those
  points is safe.
* A Source call holds the "Source turn" for its whole duration: while it has let go of the lock
  in a sleep or download, only Admin-chat calls may use the lock, never another Source's call. So
  the messages of one Post (album, description chunks) are never split by another Source's Post.
* The lock is a priority lock: Admin-chat calls (everything but `call_as`) go before Source
  calls. A Source call does not start while an Admin-chat call waits, so a Source in a loop cannot
  starve the listener. An Admin call never waits for more than the one request in flight.
  Source calls can in theory starve while the Admin chat is non-stop busy; the listener pauses
  between polls, which lets them in.
* Trade-off: a getUpdates long poll of the listener (a few seconds) still holds the lock, so a
  Source's request waits for it, and a Source's request in flight (e.g. an album upload) delays
  an Admin call by its duration. `_find_forward` (comments mode) polls getUpdates in the Source's
  thread with the lock held for up to 5 s a time.
"""

from __future__ import annotations

import dataclasses
import logging
import queue
import threading
from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Any
from contextlib import contextmanager

import httpx
from tgpost import Post, PostKey, PostStore, Poster, SendProgress

from .source import Heart

log = logging.getLogger(__name__)


class TelegramHub:
    """The bot, its lock, and the hearts it has read but not yet handed to a Source."""

    def __init__(
        self,
        http: httpx.Client,
        token: str,
        sleep: Callable[[float], None],
        clock: Callable[[], float],
        store: PostStore,
        sources: Iterable[str],
        hearted_chat: Callable[[], int | None] | None = None,
        on_dismissed: Callable[[str], None] = lambda source: None,
        admin_chat: Callable[[], int | None] | None = None,
    ) -> None:
        self._on_dismissed_source = on_dismissed  # told the Source whose Post a 💩 dismissed
        self._cond = threading.Condition(threading.Lock())
        self._held = False  # the lock is taken (guarded by `_cond`)
        self._holder: int | None = None  # thread id of the holder
        self._turn_held = False  # a Source call is under way (it may have let go of the lock)
        self._admin_waiting = 0  # Admin-chat calls waiting for the lock: Sources let them pass
        self._sleep_real = sleep
        self._downloads: dict[str, Callable[[str], bytes]] = {}
        self._active: str | None = None  # the Source whose call holds the lock
        self._username: str | None = None
        self._hearts: dict[str, list[Heart]] = {name: [] for name in sources}
        self._hearts_lock = threading.Lock()
        self._updates: queue.SimpleQueue[dict[str, Any]] = queue.SimpleQueue()
        # The Poster (and its PostStore connection) is only ever used with `_lock` held.
        self._poster = Poster(
            http, token, self._sleep, clock, store, download=self._download,
            on_hearted=self._on_hearted, on_update=self._updates.put,
            on_dismissed=self._on_dismissed, hearted_chat=hearted_chat, admin_chat=admin_chat,
        )

    # ---- what the Orchestrator does --------------------------------------------------------
    def discover(self, chat_ids: Iterable[int | str]) -> None:
        with self._exclusive():
            self._poster.discover(chat_ids)

    def repair_dismissals(self) -> None:
        """Dismiss the Posts whose 💩 an older rule swallowed (see `Poster.repair_swallowed_poos`)."""
        with self._exclusive():
            self._poster.repair_swallowed_poos()

    def poll_updates(self, timeout: int) -> None:
        """One getUpdates call, waiting up to `timeout` seconds, with the lock held (so it also
        blocks sends; keep it short). Hearts are queued for the Source their Post belongs to,
        messages and button presses for `take_updates`."""
        with self._exclusive():
            self._poster.poll_once(timeout)

    def take_updates(self) -> list[dict[str, Any]]:
        """The messages and button presses read so far (not forwards and reactions), in order."""
        taken: list[dict[str, Any]] = []
        while True:
            try:
                taken.append(self._updates.get_nowait())
            except queue.Empty:
                return taken

    def send_message(
        self, chat_id: int | str, text: str, *, parse_mode: str | None = None,
        reply_markup: dict[str, Any] | None = None,
    ) -> int | None:
        """Send one message of the Admin chat's conversation, unpaced: the 2 s gap is for channel
        Posts. The id of the sent message (None when Telegram gave none)."""
        with self._exclusive():
            return self._poster.send_message(
                chat_id, text, parse_mode=parse_mode, reply_markup=reply_markup, paced=False)

    def edit_message_text(
        self, chat_id: int | str, message_id: int, text: str, *,
        reply_markup: dict[str, Any] | None = None, parse_mode: str | None = None,
    ) -> bool:
        """Edit a message in place, unpaced like `send_message`; False when it no longer exists
        (see `Poster`)."""
        with self._exclusive():
            return self._poster.edit_message_text(
                chat_id, message_id, text, reply_markup=reply_markup, paced=False,
                parse_mode=parse_mode)

    def edit_message_reply_markup(self, chat_id: int | str, message_id: int) -> None:
        """Remove the keyboard of a message, best effort (see `Poster`)."""
        with self._exclusive():
            self._poster.edit_message_reply_markup(chat_id, message_id)

    def delete_message(self, chat_id: int | str, message_id: int) -> bool:
        """Delete a message, best effort (see `Poster.delete_message`)."""
        with self._exclusive():
            return self._poster.delete_message(chat_id, message_id)

    def set_my_commands(
        self, chat_id: int | str, commands: Sequence[tuple[str, str]]
    ) -> None:
        with self._exclusive():
            self._poster.set_my_commands(chat_id, commands)

    def delete_my_commands(self, chat_id: int | str) -> None:
        with self._exclusive():
            self._poster.delete_my_commands(chat_id)

    def leave_chat(self, chat_id: int | str) -> None:
        with self._exclusive():
            self._poster.leave_chat(chat_id)

    def send_document(
        self, chat_id: int | str, filename: str, content: bytes, caption: str | None = None
    ) -> None:
        with self._exclusive():
            self._poster.send_document(chat_id, filename, content, caption, paced=False)

    def download_file(self, file_id: str) -> bytes:
        """A file a user sent to the bot (two quick requests, with the lock held)."""
        with self._exclusive():
            return self._poster.download_file(file_id)

    def bot_username(self) -> str:
        """The bot's name without the `@` (asked once)."""
        if self._username is None:
            with self._exclusive():
                self._username = self._poster.bot_username()
        return self._username

    def answer_callback(self, query_id: str, text: str | None = None) -> None:
        with self._exclusive():
            self._poster.answer_callback(query_id, text)

    def send_warning(self, chat_id: int | str, text: str) -> None:
        with self._exclusive():
            self._poster.send_warning(chat_id, text)

    def call_as(self, source: str, call: Callable[[Poster], None]) -> None:
        """Run `call` on the Poster with the lock held, as `source` (its photo downloads go
        through that Source's client)."""
        with self._exclusive(source):
            call(self._poster)

    def end_dismissed(self, source: str) -> None:
        """Delete the Posts of `source` that a 💩 dismissed (see `Poster.end_dismissed`), in the
        Source's own turn. Sends nothing when none is pending. The lock is taken for one Post at
        a time, so the Admin chat is not held up by a long run of paced deletes."""
        pending: list[PostKey] = []
        self.call_as(source, lambda poster: pending.extend(poster.store.pending_dismissals(source)))
        for key in pending:
            self.call_as(source, self._end_one(source, key))

    def _end_one(self, source: str, key: PostKey) -> Callable[[Poster], None]:
        return lambda poster: poster.end_dismissed(source, key)

    def view(self, source: str) -> SourceTelegram:
        return SourceTelegram(self, source)

    def set_download(self, source: str, download: Callable[[str], bytes]) -> None:
        self._downloads[source] = download

    def take_hearts(self, source: str) -> list[Heart]:
        with self._hearts_lock:
            taken, self._hearts[source] = self._hearts[source], []
        return taken

    def rename_hearts(self, source: str, old: str, new: str) -> None:
        """A Watch was renamed: hearts read under the old name but not handed over yet."""
        with self._hearts_lock:
            self._hearts[source] = [
                Heart(dataclasses.replace(h.key, watch=new), h.hearted) if h.key.watch == old else h
                for h in self._hearts.get(source, [])
            ]

    def requeue_hearts(self, source: str, hearts: list[Heart]) -> None:
        """Hearts a Source could not apply: hand them over again next cycle."""
        with self._hearts_lock:
            self._hearts[source][:0] = hearts

    # ---- internals ---------------------------------------------------------------------------
    def _acquire(self, source: str | None) -> None:
        with self._cond:
            if source is None:
                self._admin_waiting += 1
                try:
                    while self._held:
                        self._cond.wait()
                finally:
                    self._admin_waiting -= 1
            else:
                while self._held or self._admin_waiting:
                    self._cond.wait()
            self._held = True
            self._holder = threading.get_ident()
            self._active = source

    def _release(self) -> None:
        with self._cond:
            self._held = False
            self._holder = None
            self._active = None
            self._cond.notify_all()

    @contextmanager
    def _exclusive(self, source: str | None = None) -> Iterator[None]:
        if source is not None:  # a Source's turn lasts the whole call, gaps included
            with self._cond:
                while self._turn_held:
                    self._cond.wait()
                self._turn_held = True
        try:
            self._acquire(source)
            try:
                yield
            finally:
                self._release()
        finally:
            if source is not None:
                with self._cond:
                    self._turn_held = False
                    self._cond.notify_all()

    @contextmanager
    def _unlocked(self) -> Iterator[None]:
        """Inside a call: give the lock up for a wait or a download and take it again after,
        with the same priority and as the same Source. Nothing may touch the Poster or the
        PostStore in between."""
        if self._holder != threading.get_ident():
            yield
            return
        source = self._active
        self._release()
        try:
            yield
        finally:
            self._acquire(source)

    def _sleep(self, seconds: float) -> None:
        with self._unlocked():
            self._sleep_real(seconds)

    def _download(self, url: str) -> bytes:
        # called by the Poster, inside a call of `_active`: photos come through that Source's
        # own client, outside the lock (a slow site must not hold up the Admin chat)
        source = self._active
        assert source is not None, "photo download outside a Source's call"
        download = self._downloads[source]
        with self._unlocked():
            return download(url)

    def _on_dismissed(self, key: PostKey) -> None:
        # runs inside the Poster's call, hub lock held: only a flag is set for the Source
        self._on_dismissed_source(key.source)

    def _on_hearted(self, key: PostKey, hearted: bool) -> None:
        with self._hearts_lock:
            queue = self._hearts.get(key.source)
            if queue is None:
                log.warning("heart on a Post of unknown Source %r ignored", key.source)
                return
            queue.append(Heart(key, hearted))


class SourceTelegram:
    """What one Source sees of Telegram (implements `tgpost.PostSender`)."""

    def __init__(self, hub: TelegramHub, source: str) -> None:
        self._hub = hub
        self._source = source

    def send_post(
        self, chat_id: int | str, key: PostKey, post: Post,
        on_progress: Callable[[SendProgress], None] = lambda p: None,
    ) -> None:
        self._hub.call_as(self._source, lambda p: p.send_post(chat_id, key, post, on_progress))

    def update_post(
        self, key: PostKey, chat_id: int | str, post: Post, surplus_text: str
    ) -> None:
        self._hub.call_as(self._source, lambda p: p.update_post(key, chat_id, post, surplus_text))

    def delete_post(self, key: PostKey, stale_text: str) -> None:
        self._hub.call_as(self._source, lambda p: p.delete_post(key, stale_text))

    def mark_gone(self, key: PostKey, marker: str, replaces: str = "") -> None:
        self._hub.call_as(self._source, lambda p: p.mark_gone(key, marker, replaces))

    def mark_post(self, key: PostKey, marker: str) -> None:
        self._hub.call_as(self._source, lambda p: p.mark_post(key, marker))

    def reply_to_post(
        self, key: PostKey, chat_id: int | str, text: str, *, in_channel: bool = False
    ) -> None:
        self._hub.call_as(
            self._source, lambda p: p.reply_to_post(key, chat_id, text, in_channel=in_channel))

    def send_warning(self, chat_id: int | str, text: str) -> None:
        self._hub.call_as(self._source, lambda p: p.send_warning(chat_id, text))

    def edit_message_text(self, chat_id: int | str, message_id: int, text: str) -> bool:
        """Edit a message of the Admin chat (a status message), unpaced: the lock is held for
        the one request only, so it never waits behind the 2 s gap of channel Posts."""
        return self._hub.edit_message_text(chat_id, message_id, text)
