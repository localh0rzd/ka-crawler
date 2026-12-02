"""Telegram Bot API notifier (sendMessage / sendMediaGroup over httpx)."""

from __future__ import annotations

import json
import logging
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx

from .client import KaClient
from .models import Listing
from .store import SentMessage, Store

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
# Telegram remembers the allowed_updates of the last getUpdates call, so every call sends the
# same full list; reactions are only delivered to a bot that is an admin of the chat.
ALLOWED_UPDATES = ["message", "message_reaction", "message_reaction_count"]
GONE_PREFIX = "❌ Nicht mehr verfügbar\n"
HEART = "❤"
FILTER_MISMATCH_TEXT = "❌ Passt nicht mehr zum Filter"  # replaces what a message that cannot be deleted showed
SURPLUS_TEXT = "–"  # replaces a description chunk that cannot be deleted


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
    sent: tuple[SentMessage, ...] = ()  # the messages confirmed so far (the message map)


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


def _fit_caption(title: str, tail: str, prefix: str = "") -> str:
    """`prefix + title + tail` within the caption limit; the title is trimmed first so the
    link in `tail` survives."""
    room = CAPTION_LIMIT - len(prefix) - len(tail)
    if len(title) > room:
        title = title[: max(room - 1, 0)] + "…"
    return (prefix + title + tail)[:CAPTION_LIMIT]


def build_caption(listing: Listing, url: str) -> str:
    """Title, price, location, link; the title is trimmed first so the link survives."""
    return _fit_caption(listing.title, "\n" + "\n".join(_header_lines(listing, url)))


def gone_caption(caption: str) -> str:
    """A posted caption (see `build_caption`) marked as no longer available."""
    parts = caption.rsplit("\n", 3)
    if len(parts) != 4:
        return (GONE_PREFIX + caption)[:CAPTION_LIMIT]
    return _fit_caption(parts[0], "\n" + "\n".join(parts[1:]), GONE_PREFIX)


def build_text_header(listing: Listing, url: str) -> str:
    return "\n".join([listing.title, *_header_lines(listing, url)])


def send_with_retries(
    send: Callable[[], httpx.Response], method: str, sleep: Callable[[float], None]
) -> httpx.Response:
    """Run one Bot API request, retrying 429 (after `retry_after`) and network / 5xx errors
    (with backoff); returns the 200 response, else raises TelegramError."""
    rate_limit_retries = 0
    server_retries = 0
    while True:
        try:
            resp = send()
        except httpx.HTTPError as exc:
            if server_retries < len(SERVER_ERROR_BACKOFF):
                sleep(SERVER_ERROR_BACKOFF[server_retries])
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
            sleep(retry_after)
            continue
        if resp.status_code >= 500 and server_retries < len(SERVER_ERROR_BACKOFF):
            sleep(SERVER_ERROR_BACKOFF[server_retries])
            server_retries += 1
            continue
        description = ""
        try:
            description = str(resp.json().get("description", ""))
        except (ValueError, AttributeError):
            pass
        raise TelegramError(f"{method}: HTTP {resp.status_code}", resp.status_code, description)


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
        return send_with_retries(
            lambda: self._post(url, data, files, payload, paced), method, self._sleep
        )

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

    def _poll_updates(self, timeout: int = FORWARD_POLL_TIMEOUT_S) -> int:
        """One getUpdates call; records every automatic forward and every heart reaction seen.
        An update is confirmed (the offset moves past it) only once it was recorded; one that
        cannot be parsed is skipped for good. Returns how many updates were confirmed."""
        try:
            resp = self._call(
                "getUpdates",
                payload={
                    "offset": self._offset,
                    "timeout": timeout,
                    "allowed_updates": ALLOWED_UPDATES,
                },
                paced=False,
            )
        except TelegramError as exc:
            if exc.status_code == 409:
                raise TelegramError(
                    "getUpdates: HTTP 409 (a webhook is set for this bot; remove it with "
                    "deleteWebhook, comments mode and reactions need getUpdates)", 409,
                ) from exc
            raise
        try:
            updates = resp.json()["result"]
        except (ValueError, KeyError, TypeError):
            return 0
        confirmed = 0
        for update in updates:
            try:
                next_offset = int(update["update_id"]) + 1
            except (KeyError, TypeError, ValueError):
                continue  # not even an id: nothing to confirm
            try:
                self._record_update(update)
            except (KeyError, TypeError, ValueError, AttributeError):
                log.warning("skipping malformed update %s", next_offset - 1)
            # a storage error (sqlite3.Error) propagates here, leaving the update unconfirmed
            self._offset = max(self._offset, next_offset)
            confirmed += 1
        return confirmed

    def poll_reactions(self) -> None:
        """Drain every pending update without waiting: forwards and heart reactions are recorded."""
        while self._poll_updates(0):
            pass

    def _record_update(self, update: dict[str, Any]) -> None:
        msg = update.get("message")
        if msg and msg.get("is_automatic_forward"):
            origin = msg["forward_origin"]
            if origin.get("type") == "channel":
                self._store.save_forward(
                    origin["chat"]["id"], origin["message_id"],
                    msg["chat"]["id"], msg["message_id"],
                )
            return
        count = update.get("message_reaction_count")
        if count:  # channels: anonymous totals per reaction
            hearted = any(
                _is_heart(r.get("type")) and int(r.get("total_count", 0)) > 0
                for r in count.get("reactions", [])
            )
            self._store.set_hearted(int(count["chat"]["id"]), int(count["message_id"]), hearted)
            return
        change = update.get("message_reaction")
        if change:  # groups / private chats: one user's change
            now = any(_is_heart(r) for r in change.get("new_reaction", []))
            before = any(_is_heart(r) for r in change.get("old_reaction", []))
            if now or before:
                who = change.get("user") or change.get("actor_chat") or {}
                self._store.set_user_heart(
                    int(change["chat"]["id"]), int(change["message_id"]), int(who.get("id", 0)), now
                )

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

    @staticmethod
    def _sent_messages(resp: httpx.Response, fallback: int | str) -> list[tuple[int, int]]:
        """(chat id, message id) of every message in a send response; empty if unreadable
        (the listing is then simply not tracked)."""
        try:
            result = resp.json()["result"]
            messages = result if isinstance(result, list) else [result]
            out: list[tuple[int, int]] = []
            for m in messages:
                chat = m.get("chat", {}).get("id", fallback)
                out.append((int(chat), int(m["message_id"])))
            return out
        except (ValueError, KeyError, TypeError, AttributeError):
            log.warning("cannot read message ids from the response; listing is not tracked")
            return []

    def send_text(self, chat_id: int | str, text: str) -> None:
        for chunk in split_text(text):
            self._send_chunk(chat_id, chunk)

    def send_warning(self, chat_id: int | str, text: str) -> None:
        self.send_text(chat_id, text)

    def _download_photos(self, listing: Listing, tmp: str) -> list[tuple[str, bytes, str]]:
        photos: list[tuple[str, bytes, str]] = []
        for i, photo_url in enumerate(listing.photo_urls[:ALBUM_LIMIT]):
            src = photo_url.replace(".AUTO", ".JPG")
            try:
                content = self._ka.download(src)
            except Exception:  # noqa: BLE001 - a missing photo must not block the alert
                continue
            path = Path(tmp) / f"photo{i}.jpg"
            path.write_bytes(content)
            photos.append((path.name, path.read_bytes(), photo_url))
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
                    for i, (name, _, _) in enumerate(photos)
                ]
                resp = self._call(
                    "sendMediaGroup",
                    data={"chat_id": str(chat_id), "media": json.dumps(media)},
                    files={name: (name, body, "image/jpeg") for name, body, _ in photos},
                )
                post_ids = self._message_ids(resp) if target is not None else ()
                sent = tuple(
                    SentMessage(c, m, "album", i, photos[i][2], build_caption(listing, url) if i == 0 else None)
                    for i, (c, m) in enumerate(self._sent_messages(resp, chat_id)[: len(photos)])
                )
                progress = replace(
                    progress, album_sent=True, post_ids=post_ids, sent=progress.sent + sent
                )
                on_progress(progress)
        if target is not None and fresh and not progress.album_sent:
            # comments mode without photos: the header alone is the channel post
            header = build_text_header(listing, url)
            resp = self._send_chunk(chat_id, header)
            sent = tuple(
                SentMessage(c, m, "header", 0, None, header)
                for c, m in self._sent_messages(resp, chat_id)
            )
            progress = replace(
                progress, album_sent=True, post_ids=self._message_ids(resp),
                sent=progress.sent + sent,
            )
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
                resp = self._send_chunk(dest, chunks[i], reply_to)
            except TelegramError as exc:
                if reply_to is not None and _is_access_error(exc):
                    raise DiscussionAccessError(
                        f"{exc}: the bot may not write into discussion group {dest}", exc.status_code
                    ) from exc
                raise
            role, pos = ("desc", i) if progress.album_sent else (("header", 0) if i == 0 else ("desc", i - 1))
            sent = tuple(
                SentMessage(c, m, role, pos, None, chunks[i])
                for c, m in self._sent_messages(resp, dest)
            )
            progress = replace(progress, chunks_sent=i + 1, sent=progress.sent + sent)
            on_progress(progress)

    # ---- keeping posted listings up to date ----------------------------------------------
    def _edit(self, row: SentMessage, method: str, **kw: Any) -> bool:
        """One edit call. "message is not modified" counts as success; a message that no longer
        exists is dropped from the map (False). Any other failure raises TelegramError."""
        try:
            self._call(method, **kw)
        except TelegramError as exc:
            text = _description(exc)
            if exc.status_code == 400 and "message is not modified" in text:
                return True
            if exc.status_code == 400 and "message to edit not found" in text:
                log.warning("message %s/%s no longer exists; dropped from the map",
                            row.chat_id, row.message_id)
                self._store.delete_message(row.chat_id, row.message_id)
                return False
            raise
        return True

    def _edit_text(self, row: SentMessage, text: str) -> None:
        done = self._edit(row, "editMessageText", payload={
            "chat_id": row.chat_id, "message_id": row.message_id, "text": text,
            "link_preview_options": {"is_disabled": True},
        })
        if done:
            self._store.update_message(row.chat_id, row.message_id, text=text)

    def _edit_caption(self, row: SentMessage, caption: str) -> None:
        done = self._edit(row, "editMessageCaption", payload={
            "chat_id": row.chat_id, "message_id": row.message_id, "caption": caption,
        })
        if done:
            self._store.update_message(row.chat_id, row.message_id, text=caption)

    def _fetch_photo(self, photo_url: str) -> bytes | None:
        try:
            return self._ka.download(photo_url.replace(".AUTO", ".JPG"))
        except Exception:  # noqa: BLE001 - retried next cycle
            log.warning("could not download %s; photo update retried next cycle", photo_url)
            return None

    def _edit_media(
        self, row: SentMessage, photo_url: str, caption: str | None, body: bytes | None = None
    ) -> bool:
        """Replace the photo of a message (multipart attach://). Slot 0 passes its caption along,
        because editMessageMedia would otherwise drop it. `body` is the photo when the caller
        has downloaded it already."""
        body = body if body is not None else self._fetch_photo(photo_url)
        if body is None:
            return False
        media: dict[str, str] = {"type": "photo", "media": "attach://photo.jpg"}
        if caption is not None:
            media["caption"] = caption
        done = self._edit(
            row, "editMessageMedia",
            data={"chat_id": str(row.chat_id), "message_id": str(row.message_id),
                  "media": json.dumps(media)},
            files={"photo.jpg": ("photo.jpg", body, "image/jpeg")},
        )
        if done:
            self._store.update_message(row.chat_id, row.message_id, photo_url=photo_url, text=caption)
        return done

    def _try_delete(self, chat_id: int, message_id: int) -> str:
        """deleteMessage: "deleted", "missing" (already gone) or "undeletable" (Telegram refuses
        for good: too old, or no delete right). Any other failure raises TelegramError."""
        try:
            self._call("deleteMessage", payload={"chat_id": chat_id, "message_id": message_id})
        except TelegramError as exc:
            text = _description(exc)
            if exc.status_code == 400 and "message to delete not found" in text:
                return "missing"
            if exc.status_code == 400 and "can't be deleted" in text:
                log.warning("message %s/%s cannot be deleted", chat_id, message_id)
                return "undeletable"
            raise
        return "deleted"

    def _neutralise(self, row: SentMessage, text: str) -> None:
        """Best effort: replace what a message that cannot be deleted shows. Failures are ignored."""
        payload: dict[str, object]
        if row.role in ("album", "extra"):
            method, payload = "editMessageCaption", {"caption": text}
        else:
            method = "editMessageText"
            payload = {"text": text, "link_preview_options": {"is_disabled": True}}
        try:
            self._call(method, payload={
                "chat_id": row.chat_id, "message_id": row.message_id, **payload})
        except TelegramError as exc:
            log.warning("could not neutralise message %s/%s: %s", row.chat_id, row.message_id, exc)

    def _delete(self, row: SentMessage, stale_text: str | None = None) -> None:
        """Delete one mapped message (and, for a channel post, its forward in the discussion
        group). A message Telegram refuses to delete is edited to `stale_text` (best effort) and
        dropped from the map like a deleted one, so it never blocks the rest of an operation."""
        forward = self._store.get_forward(row.chat_id, row.message_id)
        if forward is not None:
            self._try_delete(*forward)  # not found / undeletable: nothing more to do about it
            self._store.delete_forward(row.chat_id, row.message_id)
        if self._try_delete(row.chat_id, row.message_id) == "undeletable" and stale_text is not None:
            self._neutralise(row, stale_text)
        self._store.delete_message(row.chat_id, row.message_id)

    def _delete_keeping_map(self, row: SentMessage) -> bool:
        """Delete one mapped message; False (nothing touched, row stays in the map) when Telegram
        refuses for good. A message that is already gone counts as deleted. Its forward is only
        deleted once the message itself is gone."""
        if self._try_delete(row.chat_id, row.message_id) == "undeletable":
            return False
        forward = self._store.get_forward(row.chat_id, row.message_id)
        if forward is not None:
            self._try_delete(*forward)
            self._store.delete_forward(row.chat_id, row.message_id)
        self._store.delete_message(row.chat_id, row.message_id)
        return True

    def delete_listing(self, search_name: str, ad_id: str) -> None:
        """Delete every message of a listing's post (it no longer matches). Raises
        TelegramError on a failure; messages deleted before it are gone from the map. Messages
        that cannot be deleted are edited to say so and dropped from the map."""
        for row in reversed(self._store.messages(search_name, ad_id)):
            self._delete(row, FILTER_MISMATCH_TEXT)

    def mark_gone(self, search_name: str, ad_id: str) -> None:
        """Prefix the post's caption / header with GONE_PREFIX, then stop tracking its messages."""
        rows = self._store.messages(search_name, ad_id)
        post = next((r for r in rows if r.role == "album" and r.pos == 0), None)
        post = post or next((r for r in rows if r.role == "header"), None)
        if post is not None and not (post.text or "").startswith(GONE_PREFIX):
            if post.role == "album":
                self._edit_caption(post, gone_caption(post.text or ""))
            else:
                self._edit_text(post, (GONE_PREFIX + (post.text or ""))[:MESSAGE_LIMIT])
        self._store.delete_messages(search_name, ad_id)

    def _planned_texts(
        self, kind: str, listing: Listing, url: str
    ) -> list[tuple[str, int, str]]:
        """(role, pos, text) of every text message the post should consist of."""
        if kind == "album":
            return [("desc", i, c) for i, c in enumerate(split_text(listing.description))]
        if kind == "header_post":
            header = [("header", 0, build_text_header(listing, url))]
            return header + [("desc", i, c) for i, c in enumerate(split_text(listing.description))]
        text = build_text_header(listing, url)
        if listing.description:
            text += "\n\n" + listing.description
        chunks = split_text(text)
        return [("header", 0, chunks[0])] + [("desc", i - 1, c) for i, c in enumerate(chunks) if i]

    def update_listing(
        self, search_name: str, ad_id: str, chat_id: int | str, listing: Listing, url: str
    ) -> None:
        """Bring the messages of an already posted listing in line with `listing`.

        Edits caption / header, description chunks and photos in place, sends or deletes
        messages for added or removed chunks / photos (photos that do not fit the album go
        after the description). The map is updated after every confirmed request, so a failure
        (TelegramError) leaves exactly the unconfirmed part for the next cycle.
        """
        store = self._store
        rows = store.messages(search_name, ad_id)
        if not rows:
            return
        target = self._comments.get(chat_id)
        album = [r for r in rows if r.role == "album"]
        kind = "album" if album else ("header_post" if target is not None else "text")
        photos = listing.photo_urls

        # 1. album photos and the caption on slot 0
        keep = 0
        if album:
            desired = photos[:ALBUM_LIMIT]
            keep = min(len(album), max(len(desired), 1))
            caption = build_caption(listing, url)
            for i, row in enumerate(album[:keep]):
                media_done = False
                if i < len(desired) and row.photo_url != desired[i]:
                    media_done = self._edit_media(row, desired[i], caption if i == 0 else None)
                if i == 0 and not media_done and row.text != caption:
                    self._edit_caption(row, caption)
            for row in album[keep:]:
                self._delete(row)

        # 2. header and description chunks
        planned = self._planned_texts(kind, listing, url)
        existing = {(r.role, r.pos): r for r in rows if r.role in ("header", "desc")}
        for role, pos, text in planned:
            current = existing.get((role, pos))
            if current is not None and current.text != text:
                self._edit_text(current, text)
        wanted = {(role, pos) for role, pos, _ in planned}
        for key, stale in existing.items():
            if key not in wanted:
                self._delete(stale, SURPLUS_TEXT if stale.role == "desc" else None)
        new_chunks = [(pos, text) for role, pos, text in planned
                      if role == "desc" and ("desc", pos) not in existing]
        extras = [r for r in rows if r.role == "extra"]
        # New chunks would land behind the extra photos: take those away first and send them
        # again after the chunks (all of them, so step 3 treats the whole set as new).
        resend = bool(new_chunks and extras)
        if resend:
            for row in extras:
                self._delete(row)
        if new_chunks:
            dest, reply_to = self._destination(kind, target, rows, reply_in_chat=False)
            for pos, text in new_chunks:
                try:
                    resp = self._send_chunk(dest, text, reply_to)
                except TelegramError as exc:
                    if reply_to is not None and _is_access_error(exc):
                        raise DiscussionAccessError(
                            f"{exc}: the bot may not write into discussion group {dest}",
                            exc.status_code,
                        ) from exc
                    raise
                store.add_messages(search_name, ad_id, [
                    SentMessage(c, m, "desc", pos, None, text)
                    for c, m in self._sent_messages(resp, dest)
                ])

        # 3. extra photos (those that do not fit the album), after the description
        old = [] if resend else extras
        want = photos[keep:]
        if len(want) > len(old) and old[(len(old) // ALBUM_LIMIT) * ALBUM_LIMIT:]:
            self._merge_extras(search_name, ad_id, kind, target, rows, old, want)
            return
        for row, photo_url in zip(old, want, strict=False):
            if row.photo_url != photo_url:
                self._edit_media(row, photo_url, None)
        for row in old[len(want):]:
            self._delete(row)
        new = want[len(old):]
        if new:
            bodies = self._fetch_all(new)
            if bodies is not None:
                dest, reply_to = self._destination(kind, target, rows, reply_in_chat=True)
                self._send_extras(search_name, ad_id, dest, reply_to, new, bodies, base=len(old))

    def _merge_extras(
        self, search_name: str, ad_id: str, kind: str, target: CommentTarget | None,
        rows: list[SentMessage], old: list[SentMessage], want: list[str],
    ) -> None:
        """New photos arrived and the last group of extras is not full. Telegram cannot add to an
        album, so that group is deleted and sent again together with the new photos (one post).
        Full groups are never touched. A message that cannot be deleted (48 h limit) stays, with
        everything before it, and only what follows it is sent as one album."""
        start = (len(old) // ALBUM_LIMIT) * ALBUM_LIMIT
        for row, photo_url in zip(old[:start], want[:start], strict=True):
            if row.photo_url != photo_url:
                self._edit_media(row, photo_url, None)
        tail = old[start:]
        bodies = self._fetch_all(want[start:])
        if bodies is None:  # delete nothing; retried next cycle
            for row, photo_url in zip(tail, want[start:], strict=False):
                if row.photo_url != photo_url:
                    self._edit_media(row, photo_url, None)
            return
        dest, reply_to = self._destination(kind, target, rows, reply_in_chat=True)
        survivors = len(tail)
        for i in range(len(tail) - 1, -1, -1):
            if not self._delete_keeping_map(tail[i]):
                survivors = i + 1
                break
            survivors = i
        for i in range(survivors):
            if tail[i].photo_url != want[start + i]:
                self._edit_media(tail[i], want[start + i], None, bodies[i])
        self._send_extras(
            search_name, ad_id, dest, reply_to, want[start + survivors:], bodies[survivors:],
            base=start + survivors,
        )

    def _fetch_all(self, urls: list[str]) -> list[bytes] | None:
        """Download every photo; None when one fails (skipping it would shift the slots)."""
        bodies = [self._fetch_photo(u) for u in urls]
        return None if any(b is None for b in bodies) else [b for b in bodies if b is not None]

    def _destination(
        self, kind: str, target: CommentTarget | None, rows: list[SentMessage], *, reply_in_chat: bool
    ) -> tuple[int | str, int | None]:
        """Where new messages of a post go: (chat, message to reply to)."""
        post = [r for r in rows if r.role in ("album", "header")]
        if target is not None and kind != "text":
            ids = tuple(r.message_id for r in post if r.chat_id == target.channel_id)
            return target.discussion_id, self._find_forward(target, ids)
        chat = post[0].chat_id if post else rows[0].chat_id
        return chat, (post[0].message_id if post and reply_in_chat else None)

    def _send_extras(
        self, search_name: str, ad_id: str, dest: int | str, reply_to: int | None,
        urls: list[str], bodies: list[bytes], base: int,
    ) -> None:
        for start in range(0, len(urls), ALBUM_LIMIT):
            group = list(zip(urls[start:start + ALBUM_LIMIT],
                             bodies[start:start + ALBUM_LIMIT], strict=True))
            data = {"chat_id": str(dest)}
            if reply_to is not None:
                data["reply_parameters"] = json.dumps({"message_id": reply_to})
            if len(group) == 1:
                resp = self._call("sendPhoto", data=data,
                                  files={"photo": ("photo.jpg", group[0][1], "image/jpeg")})
            else:
                data["media"] = json.dumps([
                    {"type": "photo", "media": f"attach://photo{i}.jpg"} for i in range(len(group))
                ])
                resp = self._call("sendMediaGroup", data=data, files={
                    f"photo{i}.jpg": (f"photo{i}.jpg", body, "image/jpeg")
                    for i, (_, body) in enumerate(group)
                })
            sent = self._sent_messages(resp, dest)
            self._store.add_messages(search_name, ad_id, [
                SentMessage(c, m, "extra", base + start + i, group[i][0], None)
                for i, (c, m) in enumerate(sent[: len(group)])
            ])


def _is_heart(reaction: object) -> bool:
    if not isinstance(reaction, dict) or reaction.get("type") != "emoji":
        return False
    return str(reaction.get("emoji", "")).replace("\ufe0f", "") == HEART


def _description(exc: TelegramError) -> str:
    return exc.description.lower()


def _is_access_error(exc: TelegramError) -> bool:
    text = exc.description.lower()
    return exc.status_code == 403 or "not a member" in text or "not enough rights" in text
