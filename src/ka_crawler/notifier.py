"""Telegram Bot API notifier (sendMessage / sendMediaGroup over httpx)."""

from __future__ import annotations

import json
import logging
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path

import httpx

from .client import KaClient
from .models import Listing
from .store import Store

log = logging.getLogger(__name__)

API = "https://api.telegram.org"
CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096
ALBUM_LIMIT = 10
MAX_RATE_LIMIT_RETRIES = 3
SERVER_ERROR_BACKOFF = (1.0, 3.0)
TELEGRAM_MIN_GAP_S = 2.0  # min pause between the end of one Telegram send and the next start
FORWARD_POLL_TIMEOUT_S = 5  # long-poll length of one getUpdates call while waiting for a forward
FORWARD_WAIT_S = 60.0  # give up waiting for the automatic forward of a channel post after this


class TelegramError(Exception):
    """A Telegram request ultimately failed."""

    def __init__(
        self, message: str, status_code: int | None = None, description: str = ""
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.description = description  # Telegram's own explanation, if it sent one


class ChatLookupError(TelegramError):
    """Startup: getChat for a target chat failed (bot not a member, unknown chat, ...)."""


class ForwardNotFound(TelegramError):
    """The automatic forward of a channel post did not show up in the discussion group."""


class DiscussionAccessError(TelegramError):
    """The bot may not write into the channel's discussion group."""


@dataclass(frozen=True)
class CommentTarget:
    """A channel whose posts get their description as comments in the linked discussion group."""

    channel_id: int
    discussion_id: int


@dataclass(frozen=True)
class SendProgress:
    """What of one listing's notification Telegram has already confirmed."""

    album_sent: bool = False
    chunks_sent: int = 0
    post_ids: tuple[int, ...] = ()  # channel message ids of the album / header post (comments mode)


def split_text(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """Split text into chunks of at most `limit` chars; joining them gives the text back."""
    chunks: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = max(rest.rfind("\n", 0, limit), rest.rfind(" ", 0, limit))
        cut = cut + 1 if cut > limit // 2 else limit
        chunks.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        chunks.append(rest)
    return chunks


def _header_lines(listing: Listing, url: str) -> list[str]:
    price = listing.price_text or "kein Preis"
    return [price, listing.location, url]


def build_caption(listing: Listing, url: str) -> str:
    """Title, price, location, link; the title is trimmed first so the link survives."""
    tail = "\n" + "\n".join(_header_lines(listing, url))
    room = CAPTION_LIMIT - len(tail)
    title = listing.title
    if len(title) > room:
        title = title[: max(room - 1, 0)] + "…"
    return (title + tail)[:CAPTION_LIMIT]


def build_text_header(listing: Listing, url: str) -> str:
    return "\n".join([listing.title, *_header_lines(listing, url)])


class Notifier:
    def __init__(
        self,
        http: httpx.Client,
        token: str,
        sleep: Callable[[float], None],
        ka: KaClient,
        clock: Callable[[], float],
        store: Store,
    ) -> None:
        self._http = http
        self._token = token
        self._sleep = sleep
        self._ka = ka
        self._clock = clock
        self._store = store
        self._last_send_end: float | None = None
        self._comments: dict[int | str, CommentTarget] = {}
        self._offset = 0  # getUpdates offset: every update below it is confirmed

    def _pace(self) -> None:
        """Sleep only the remainder of TELEGRAM_MIN_GAP_S since the previous send finished."""
        if self._last_send_end is None:
            return
        remaining = TELEGRAM_MIN_GAP_S - (self._clock() - self._last_send_end)
        if remaining > 0:
            self._sleep(remaining)

    def _post(
        self,
        url: str,
        data: dict[str, str] | None,
        files: dict[str, tuple[str, bytes, str]] | None,
        payload: dict[str, object] | None,
        paced: bool,
    ) -> httpx.Response:
        if not paced:  # getChat / getUpdates: neither delayed by nor counted for the send gap
            if files is not None:
                return self._http.post(url, data=data, files=files)
            return self._http.post(url, json=payload)
        self._pace()
        try:
            if files is not None:
                return self._http.post(url, data=data, files=files)
            return self._http.post(url, json=payload)
        finally:
            self._last_send_end = self._clock()

    def _call(
        self,
        method: str,
        *,
        data: dict[str, str] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
        payload: dict[str, object] | None = None,
        paced: bool = True,
    ) -> httpx.Response:
        url = f"{API}/bot{self._token}/{method}"
        rate_limit_retries = 0
        server_retries = 0
        while True:
            try:
                resp = self._post(url, data, files, payload, paced)
            except httpx.HTTPError as exc:
                if server_retries < len(SERVER_ERROR_BACKOFF):
                    self._sleep(SERVER_ERROR_BACKOFF[server_retries])
                    server_retries += 1
                    continue
                raise TelegramError(f"{method}: {type(exc).__name__}") from exc
            if resp.status_code == 200:
                return resp
            if resp.status_code == 429 and rate_limit_retries < MAX_RATE_LIMIT_RETRIES:
                retry_after = 1.0
                try:
                    retry_after = float(resp.json()["parameters"]["retry_after"])
                except (ValueError, KeyError, TypeError):
                    pass
                rate_limit_retries += 1
                self._sleep(retry_after)
                continue
            if resp.status_code >= 500 and server_retries < len(SERVER_ERROR_BACKOFF):
                self._sleep(SERVER_ERROR_BACKOFF[server_retries])
                server_retries += 1
                continue
            description = ""
            try:
                description = str(resp.json().get("description", ""))
            except (ValueError, AttributeError):
                pass
            raise TelegramError(f"{method}: HTTP {resp.status_code}", resp.status_code, description)

    def _send_chunk(
        self, chat_id: int | str, chunk: str, reply_to: int | None = None
    ) -> httpx.Response:
        payload: dict[str, object] = {
            "chat_id": chat_id,
            "text": chunk,
            "link_preview_options": {"is_disabled": True},
        }
        if reply_to is not None:
            payload["reply_parameters"] = {"message_id": reply_to}
        return self._call("sendMessage", payload=payload)

    # ---- channel posts with the description as comments ----------------------------------
    def discover(self, chat_ids: Iterable[int | str]) -> None:
        """Startup: ask Telegram what each target chat is (one getChat per distinct id).

        A channel with a linked discussion group switches to comments mode. Raises
        ChatLookupError, naming the chat, when a chat cannot be looked up.
        """
        for chat_id in dict.fromkeys(chat_ids):
            try:
                resp = self._call("getChat", payload={"chat_id": chat_id}, paced=False)
                chat = resp.json()["result"]
                kind, channel_id = chat.get("type"), chat["id"]
                linked = chat.get("linked_chat_id")
            except (TelegramError, ValueError, KeyError, TypeError, AttributeError) as exc:
                raise ChatLookupError(
                    f"cannot look up Telegram chat {chat_id} ({exc}). Is the bot a member of it "
                    "(for a channel: an admin)? Check default_chat_id / chat_id."
                ) from exc
            if kind != "channel":
                continue
            if isinstance(linked, int) and not isinstance(linked, bool):
                self._comments[chat_id] = CommentTarget(channel_id, linked)
                log.info(
                    "chat %s is a channel; descriptions go to its comment thread in %s",
                    chat_id, linked,
                )
            else:
                log.info(
                    "chat %s is a channel without a linked discussion group; descriptions "
                    "are posted as follow-up posts in the channel",
                    chat_id,
                )

    def _poll_updates(self) -> None:
        """One getUpdates long poll; records every automatic forward seen, confirms updates."""
        try:
            resp = self._call(
                "getUpdates",
                payload={
                    "offset": self._offset,
                    "timeout": FORWARD_POLL_TIMEOUT_S,
                    "allowed_updates": ["message"],
                },
                paced=False,
            )
        except TelegramError as exc:
            if exc.status_code == 409:
                raise TelegramError(
                    "getUpdates: HTTP 409 (a webhook is set for this bot; remove it with "
                    "deleteWebhook, comments mode needs getUpdates)", 409,
                ) from exc
            raise
        try:
            updates = resp.json()["result"]
        except (ValueError, KeyError, TypeError):
            return
        for update in updates:
            try:
                self._offset = max(self._offset, int(update["update_id"]) + 1)
                msg = update.get("message") or {}
                if not msg.get("is_automatic_forward"):
                    continue
                origin = msg["forward_origin"]
                if origin.get("type") != "channel":
                    continue
                self._store.save_forward(
                    origin["chat"]["id"], origin["message_id"],
                    msg["chat"]["id"], msg["message_id"],
                )
            except (KeyError, TypeError, ValueError, AttributeError):
                continue

    def _find_forward(self, target: CommentTarget, post_ids: tuple[int, ...]) -> int:
        """Message id, in the discussion group, of the forward of this post (the first album
        item that has one). Looks in the store first, then long-polls getUpdates for up to
        FORWARD_WAIT_S on the injected clock."""
        deadline = self._clock() + FORWARD_WAIT_S
        while True:
            for post_id in post_ids:
                found = self._store.get_forward(target.channel_id, post_id)
                if found is not None and found[0] == target.discussion_id:
                    return found[1]
            if self._clock() >= deadline:
                raise ForwardNotFound(
                    f"the automatic forward of channel post {post_ids[0]} did not appear in "
                    f"discussion group {target.discussion_id} within {FORWARD_WAIT_S:.0f} s"
                )
            self._poll_updates()

    @staticmethod
    def _message_ids(resp: httpx.Response) -> tuple[int, ...]:
        try:
            result = resp.json()["result"]
            messages = result if isinstance(result, list) else [result]
            ids = tuple(int(m["message_id"]) for m in messages)
        except (ValueError, KeyError, TypeError) as exc:
            raise TelegramError("response has no message id") from exc
        if not ids:
            raise TelegramError("response has no message id")
        return ids

    def send_text(self, chat_id: int | str, text: str) -> None:
        for chunk in split_text(text):
            self._send_chunk(chat_id, chunk)

    def send_warning(self, chat_id: int | str, text: str) -> None:
        self.send_text(chat_id, text)

    def _download_photos(self, listing: Listing, tmp: str) -> list[tuple[str, bytes]]:
        photos: list[tuple[str, bytes]] = []
        for i, photo_url in enumerate(listing.photo_urls[:ALBUM_LIMIT]):
            src = photo_url.replace(".AUTO", ".JPG")
            try:
                content = self._ka.download(src)
            except Exception:  # noqa: BLE001 - a missing photo must not block the alert
                continue
            path = Path(tmp) / f"photo{i}.jpg"
            path.write_bytes(content)
            photos.append((path.name, path.read_bytes()))
        return photos

    def send_listing(
        self,
        chat_id: int | str,
        listing: Listing,
        url: str,
        progress: SendProgress = SendProgress(),  # noqa: B008 - frozen, safe as default
        on_progress: Callable[[SendProgress], None] = lambda p: None,
    ) -> None:
        """Send album (if any) and description; resume after `progress`.

        For a channel with a linked discussion group (see `discover`) the album, or a
        text-only header, is the channel post and the description goes into the discussion
        group as replies to the post's automatic forward, i.e. into its comment thread.

        `on_progress` is called after every request Telegram confirmed, so the caller can
        persist it. Raises TelegramError; whatever was confirmed before stays confirmed.
        """
        target = self._comments.get(chat_id)
        with tempfile.TemporaryDirectory(prefix="ka-crawler-") as tmp:
            # Once anything was sent, the delivery mode (album vs text-only) is fixed.
            fresh = not progress.album_sent and progress.chunks_sent == 0
            photos = self._download_photos(listing, tmp) if fresh else []
            if photos:
                media = [
                    {
                        "type": "photo",
                        "media": f"attach://{name}",
                        **({"caption": build_caption(listing, url)} if i == 0 else {}),
                    }
                    for i, (name, _) in enumerate(photos)
                ]
                resp = self._call(
                    "sendMediaGroup",
                    data={"chat_id": str(chat_id), "media": json.dumps(media)},
                    files={name: (name, body, "image/jpeg") for name, body in photos},
                )
                post_ids = self._message_ids(resp) if target is not None else ()
                progress = replace(progress, album_sent=True, post_ids=post_ids)
                on_progress(progress)
        if target is not None and fresh and not progress.album_sent:
            # comments mode without photos: the header alone is the channel post
            resp = self._send_chunk(chat_id, build_text_header(listing, url))
            progress = replace(progress, album_sent=True, post_ids=self._message_ids(resp))
            on_progress(progress)
        if progress.album_sent:
            text = listing.description
        else:
            text = build_text_header(listing, url)
            if listing.description:
                text += "\n\n" + listing.description
        chunks = split_text(text)
        pending = range(progress.chunks_sent, len(chunks))
        dest, reply_to = chat_id, None
        if target is not None and progress.post_ids and pending:
            reply_to = self._find_forward(target, progress.post_ids)
            dest = target.discussion_id
        for i in pending:
            try:
                self._send_chunk(dest, chunks[i], reply_to)
            except TelegramError as exc:
                if reply_to is not None and _is_access_error(exc):
                    raise DiscussionAccessError(
                        f"{exc}: the bot may not write into discussion group {dest}", exc.status_code
                    ) from exc
                raise
            progress = replace(progress, chunks_sent=i + 1)
            on_progress(progress)


def _is_access_error(exc: TelegramError) -> bool:
    text = exc.description.lower()
    return exc.status_code == 403 or "not a member" in text or "not enough rights" in text
