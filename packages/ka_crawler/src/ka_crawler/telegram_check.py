"""Startup validation of the Telegram setup: token, webhook, and the bot's rights in every chat.

Runs before anything else (before Kleinanzeigen requests and before the state file is opened)
and sends no message to any chat.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import httpx

from .config import Config
from .notifier import API, TelegramError, send_with_retries

log = logging.getLogger(__name__)

TOKEN_HINT = "Telegram rejected the bot token; check TELEGRAM_BOT_TOKEN"
CHAT_HINT = "Is the bot a member of it (for a channel: an admin)?"
GROUP_TYPES = ("group", "supergroup")


class TelegramConfigError(TelegramError):
    """Startup: the Telegram setup cannot work (bad token, webhook, chat without rights, ...)."""


class _ChatProblem(Exception):
    """One chat is misconfigured; the message says how to fix it."""


def check_telegram(
    config: Config, http: httpx.Client, sleep: Callable[[float], None]
) -> None:
    """Validate the Telegram setup; raises TelegramConfigError listing what is wrong.

    Token, reachability and webhook problems abort at once; problems with chats are collected
    and reported together.
    """
    token = config.bot_token or ""

    def call(method: str, **payload: object) -> Any:
        """The `result` of one Bot API call; a TelegramError for a refusal, a
        TelegramConfigError for 'cannot reach Telegram' and for a bad token string."""
        url = f"{API}/bot{token}/{method}"
        try:
            resp = send_with_retries(lambda: http.post(url, json=payload), method, sleep)
        except httpx.InvalidURL:  # control characters in the token; its text holds the token
            raise TelegramConfigError(TOKEN_HINT) from None
        except TelegramError as exc:
            if exc.status_code is None or exc.status_code >= 500 or exc.status_code == 429:
                raise TelegramConfigError(
                    f"cannot reach Telegram ({exc}); check the network connection"
                ) from exc
            raise
        try:
            return resp.json()["result"]
        except (ValueError, KeyError, TypeError) as exc:
            raise TelegramConfigError(f"{method}: malformed response from Telegram") from exc

    try:
        me = call("getMe")
    except TelegramConfigError:
        raise
    except TelegramError as exc:
        if exc.status_code in (401, 404):
            raise TelegramConfigError(TOKEN_HINT) from exc
        raise TelegramConfigError(f"Telegram refused the bot ({exc})") from exc
    try:
        bot_id, username = _int(me["id"]), str(me.get("username", ""))
        can_read_all = me.get("can_read_all_group_messages") is True
    except (KeyError, TypeError, AttributeError) as exc:
        raise TelegramConfigError("getMe: malformed response from Telegram") from exc

    try:
        webhook = call("getWebhookInfo")
        has_webhook = bool(webhook.get("url"))
    except TelegramConfigError:
        raise
    except (TelegramError, AttributeError) as exc:
        raise TelegramConfigError(f"getWebhookInfo failed ({exc})") from exc
    if has_webhook:
        raise TelegramConfigError(
            "a webhook is set for this bot, but the crawler reads updates with getUpdates, "
            "which Telegram refuses while a webhook is set; remove it with deleteWebhook "
            "(curl \"https://api.telegram.org/bot<TOKEN>/deleteWebhook\")"
        )

    chats = _chat_keys(config)
    problems: list[str] = []
    for chat_id, (keys, is_target) in chats.items():
        try:
            _check_chat(call, chat_id, bot_id, can_read_all, is_target)
        except _ChatProblem as exc:
            problems.append(f"chat {chat_id} ({', '.join(keys)}): {exc}")
    if problems:
        raise TelegramConfigError(
            "Telegram setup problems:\n" + "\n".join(f"  - {p}" for p in problems)
        )
    log.info("Telegram check ok: bot @%s, %d chat(s)", username, len(chats))


def _int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("not an integer")
    return value


def _chat_keys(config: Config) -> dict[int | str, tuple[list[str], bool]]:
    """Every distinct chat -> (config keys naming it, whether the bot posts notifications there
    as opposed to only sending warnings)."""
    found: dict[str, tuple[int | str, list[str], bool]] = {}

    def add(chat_id: int | str | None, key: str, target: bool) -> None:
        if chat_id is None:
            return
        _, keys, was_target = found.setdefault(str(chat_id), (chat_id, [], False))
        if key not in keys:
            keys.append(key)
        found[str(chat_id)] = (chat_id, keys, was_target or target)

    add(config.default_chat_id, "default_chat_id", True)
    for search in config.searches:
        add(search.chat_id, f"chat_id of search '{search.name}'", True)
    add(config.admin_chat_id, "admin_chat_id", False)
    return {chat_id: (keys, target) for chat_id, keys, target in found.values()}


def _check_chat(
    call: Callable[..., Any], chat_id: int | str, bot_id: int, can_read_all: bool, is_target: bool
) -> None:
    """Raises _ChatProblem when the bot cannot post to the chat (and, for a channel used as a
    target, cannot read the forwarded posts in its discussion group)."""
    try:
        chat = call("getChat", chat_id=chat_id)
        kind = chat.get("type")
        linked = chat.get("linked_chat_id")
        can_send = (chat.get("permissions") or {}).get("can_send_messages")
    except TelegramConfigError:
        raise
    except (TelegramError, AttributeError) as exc:
        raise _ChatProblem(f"cannot look up the chat ({_describe(exc)}). {CHAT_HINT}") from exc
    if kind == "private":
        try:
            call("sendChatAction", chat_id=chat_id, action="typing")  # sends no message
        except TelegramConfigError:
            raise
        except TelegramError as exc:
            raise _ChatProblem(
                f"the bot cannot write to this private chat ({_describe(exc)}); open the bot "
                "in Telegram and press Start (or unblock it)"
            ) from exc
        return
    _check_member(call, chat_id, kind, bot_id, can_send)
    if kind == "channel" and is_target and isinstance(linked, int):
        _check_discussion(call, chat_id, linked, bot_id, can_read_all)


def _check_discussion(
    call: Callable[..., Any], channel_id: int | str, group_id: int, bot_id: int, can_read_all: bool
) -> None:
    where = f"discussion group {group_id} of channel {channel_id}"
    try:
        group = call("getChat", chat_id=group_id)
        kind = group.get("type")
        can_send = (group.get("permissions") or {}).get("can_send_messages")
    except TelegramConfigError:
        raise
    except (TelegramError, AttributeError) as exc:
        raise _ChatProblem(
            f"cannot look up the {where} ({_describe(exc)}). Add the bot to the group as an administrator"
        ) from exc
    try:
        status = _check_member(call, group_id, kind, bot_id, can_send, where)
    except _ChatProblem as exc:
        raise _ChatProblem(f"{exc} Add the bot to the group as an administrator.") from exc
    if status not in ("creator", "administrator") and not can_read_all:
        raise _ChatProblem(
            f"the bot cannot see the forwarded posts of channel {channel_id} in its {where}: "
            "it is not an administrator there and privacy mode is on. Add the bot to the group "
            "as an administrator."
        )


def _check_member(
    call: Callable[..., Any], chat_id: int | str, kind: object, bot_id: int,
    group_can_send: object, where: str = "this chat",
) -> str:
    """The bot's membership status in a channel or group; _ChatProblem if it cannot post."""
    try:
        member = call("getChatMember", chat_id=chat_id, user_id=bot_id)
        status = str(member.get("status"))
    except TelegramConfigError:
        raise
    except (TelegramError, AttributeError) as exc:
        raise _ChatProblem(f"cannot read the bot's membership in {where} ({_describe(exc)})") from exc
    if status == "creator":
        return status
    if kind == "channel":
        if status != "administrator" or member.get("can_post_messages") is not True:
            raise _ChatProblem(
                f"the bot is not an administrator of {where} with the Post messages right; "
                "add it as an administrator and allow it to post messages."
            )
        return status
    if kind not in GROUP_TYPES:
        raise _ChatProblem(f"unsupported chat type {kind!r}")
    if status == "administrator":
        return status
    if status == "member":
        if group_can_send is False:
            raise _ChatProblem(
                f"members of {where} may not send messages; make the bot an administrator "
                "or allow members to send messages."
            )
    elif status == "restricted":
        if member.get("is_member") is not True or member.get("can_send_messages") is not True:
            raise _ChatProblem(
                f"the bot is restricted in {where} and may not send messages; lift the "
                "restriction or make the bot an administrator."
            )
    else:  # left, kicked, or something unknown
        raise _ChatProblem(
            f"the bot is not a member of {where} (status: {status}); add it to the group."
        )
    return str(status)


def _describe(exc: Exception) -> str:
    description = getattr(exc, "description", "")
    return f"{exc}: {description}" if description else str(exc)
