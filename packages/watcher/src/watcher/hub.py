"""The Orchestrator's single owner of the Telegram bot.

One `Poster` serves every Source. All calls go through one lock, so the 2 s send pacing, the
getUpdates offset and the Message map writes of the Poster are shared by all Sources, and
only one request is in flight at a time. A Source gets a `SourceTelegram` view that takes the
lock per call; callbacks (the `on_progress` of `send_post`) run in the calling Source's thread,
holding the lock.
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
    ) -> None:
        self._lock = threading.Lock()
        self._downloads: dict[str, Callable[[str], bytes]] = {}
        self._active: str | None = None  # the Source whose call holds the lock
        self._username: str | None = None
        self._hearts: dict[str, list[Heart]] = {name: [] for name in sources}
        self._hearts_lock = threading.Lock()
        self._updates: queue.SimpleQueue[dict[str, Any]] = queue.SimpleQueue()
        # The Poster (and its PostStore connection) is only ever used with `_lock` held.
        self._poster = Poster(
            http, token, sleep, clock, store, download=self._download,
            on_hearted=self._on_hearted, on_update=self._updates.put,
        )

    # ---- what the Orchestrator does --------------------------------------------------------
    def discover(self, chat_ids: Iterable[int | str]) -> None:
        with self._exclusive():
            self._poster.discover(chat_ids)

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
        reply_markup: dict[str, Any] | None = None,
    ) -> bool:
        """Edit a message in place, unpaced like `send_message`; False when it no longer exists
        (see `Poster`)."""
        with self._exclusive():
            return self._poster.edit_message_text(
                chat_id, message_id, text, reply_markup=reply_markup, paced=False)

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

    def drop_hearts(self, source: str, watch: str) -> None:
        """A Watch was removed: forget the hearts for it that were not handed over yet."""
        with self._hearts_lock:
            self._hearts[source] = [h for h in self._hearts.get(source, []) if h.key.watch != watch]

    def requeue_hearts(self, source: str, hearts: list[Heart]) -> None:
        """Hearts a Source could not apply: hand them over again next cycle."""
        with self._hearts_lock:
            self._hearts[source][:0] = hearts

    # ---- internals ---------------------------------------------------------------------------
    @contextmanager
    def _exclusive(self, source: str | None = None) -> Iterator[None]:
        with self._lock:
            self._active = source
            try:
                yield
            finally:
                self._active = None

    def _download(self, url: str) -> bytes:
        # called by the Poster, inside a call of `_active`: photos come through that Source's
        # own client
        assert self._active is not None, "photo download outside a Source's call"
        return self._downloads[self._active](url)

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

    def reply_to_post(self, key: PostKey, chat_id: int | str, text: str) -> None:
        self._hub.call_as(self._source, lambda p: p.reply_to_post(key, chat_id, text))

    def send_warning(self, chat_id: int | str, text: str) -> None:
        self._hub.call_as(self._source, lambda p: p.send_warning(chat_id, text))

    def edit_message_text(self, chat_id: int | str, message_id: int, text: str) -> bool:
        """Edit a message of the Admin chat (a status message), unpaced: the lock is held for
        the one request only, so it never waits behind the 2 s gap of channel Posts."""
        return self._hub.edit_message_text(chat_id, message_id, text)
