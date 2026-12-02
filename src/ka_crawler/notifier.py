"""Telegram Bot API notifier (sendMessage / sendMediaGroup over httpx)."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

import httpx

from .client import KaClient
from .models import Listing

API = "https://api.telegram.org"
CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096
ALBUM_LIMIT = 10
MAX_RATE_LIMIT_RETRIES = 3
SERVER_ERROR_BACKOFF = (1.0, 3.0)
TELEGRAM_MIN_GAP_S = 2.0  # min pause between the end of one Telegram send and the next start


class TelegramError(Exception):
    """A Telegram request ultimately failed."""


@dataclass(frozen=True)
class SendProgress:
    """What of one listing's notification Telegram has already confirmed."""

    album_sent: bool = False
    chunks_sent: int = 0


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
    ) -> None:
        self._http = http
        self._token = token
        self._sleep = sleep
        self._ka = ka
        self._clock = clock
        self._last_send_end: float | None = None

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
    ) -> httpx.Response:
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
    ) -> None:
        url = f"{API}/bot{self._token}/{method}"
        rate_limit_retries = 0
        server_retries = 0
        while True:
            try:
                resp = self._post(url, data, files, payload)
            except httpx.HTTPError as exc:
                if server_retries < len(SERVER_ERROR_BACKOFF):
                    self._sleep(SERVER_ERROR_BACKOFF[server_retries])
                    server_retries += 1
                    continue
                raise TelegramError(f"{method}: {type(exc).__name__}") from exc
            if resp.status_code == 200:
                return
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
            raise TelegramError(f"{method}: HTTP {resp.status_code}")

    def _send_chunk(self, chat_id: int | str, chunk: str) -> None:
        self._call(
            "sendMessage",
            payload={
                "chat_id": chat_id,
                "text": chunk,
                "link_preview_options": {"is_disabled": True},
            },
        )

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

        `on_progress` is called after every request Telegram confirmed, so the caller can
        persist it. Raises TelegramError; whatever was confirmed before stays confirmed.
        """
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
                self._call(
                    "sendMediaGroup",
                    data={"chat_id": str(chat_id), "media": json.dumps(media)},
                    files={name: (name, body, "image/jpeg") for name, body in photos},
                )
                progress = replace(progress, album_sent=True)
                on_progress(progress)
        if progress.album_sent:
            text = listing.description
        else:
            text = build_text_header(listing, url)
            if listing.description:
                text += "\n\n" + listing.description
        chunks = split_text(text)
        for i in range(progress.chunks_sent, len(chunks)):
            self._send_chunk(chat_id, chunks[i])
            progress = replace(progress, chunks_sent=i + 1)
            on_progress(progress)
