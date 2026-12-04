"""Bot API plumbing shared by posting and the startup check: errors and request retries."""

from __future__ import annotations

from collections.abc import Callable

import httpx

API = "https://api.telegram.org"
MAX_RATE_LIMIT_RETRIES = 3
SERVER_ERROR_BACKOFF = (1.0, 3.0)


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
