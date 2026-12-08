"""Startup validation of the Telegram setup: token, webhook, and the bot's rights in every chat.

Runs before anything else (before any Source request and before the state file is opened)
and sends no message to any chat.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

import httpx

from .telegram import API, TelegramError, send_with_retries

log = logging.getLogger(__name__)

TOKEN_HINT = "Telegram rejected the bot token; check TELEGRAM_BOT_TOKEN"
CHAT_HINT = "Is the bot a member of it (for a channel: an admin)?"
GROUP_TYPES = ("group", "supergroup")


class TelegramConfigError(TelegramError):
    """Startup: the Telegram setup cannot work (bad token, webhook, chat without rights, ...)."""


@dataclass(frozen=True)
class ChatUse:
    """A chat the bot must be able to use, and what names it in the config (for the error
    message). `target` chats receive Posts; others only warnings."""

    chat_id: int | str
    label: str
    target: bool


Call = Callable[..., Any]
"""`call("getChat", chat_id=...)`: the `result` of one Bot API call; a TelegramError for a
refusal, a TelegramConfigError for 'cannot reach Telegram' and for a bad token string."""

CHANNEL_RIGHTS = (
    ("Post messages", "can_post_messages"),
    ("Edit messages", "can_edit_messages"),
    ("Delete messages", "can_delete_messages"),
)
Rights = tuple[tuple[str, bool], ...]  # (what the bot may do, whether it may), in report order
HEARTED_REACTIONS = ("❤", "💩")  # the Hearted chat must allow both (start and stop following)
# Bump it whenever what a check decides or says changes, so stored checks are redone at the
# next start. A stored check without a version is version 1.
CHECK_VERSION = 2
STALE_HEARTED = (
    "this chat was last checked before the Hearted chat existed; send its @username here "
    "(or forward one of its posts) to check it again.",
)


@dataclass(frozen=True)
class BotInfo:
    """What getMe says about the bot itself."""

    bot_id: int
    username: str
    can_read_all_group_messages: bool


@dataclass(frozen=True)
class ChatCheck:
    """The result of checking one chat: what the bot is there and whether it can post.

    `problems` says what to fix, in order; empty when the chat is usable. For a channel with a
    linked discussion group the group's facts are filled in too (when it could be looked up).
    """

    chat_id: int | str
    kind: str  # Telegram's chat type, or "?" when the chat could not be looked up
    title: str
    status: str = ""  # the bot's status there (administrator, member, ...); "" when unknown
    rights: Rights = ()
    linked_id: int | None = None
    linked_title: str = ""
    linked_status: str = ""
    linked_rights: Rights = ()
    problems: tuple[str, ...] = ()
    # What the Hearted chat needs on top of `problems`: why this chat cannot be the Hearted chat
    # (no delete right, ❤ or 💩 not an allowed reaction). Independent of `ok`.
    hearted_problems: tuple[str, ...] = ()
    # For a group: the channel it is the discussion group of (getChat's `linked_chat_id` of a
    # supergroup). Not `linked_id`, which for a channel is its discussion group.
    channel_id: int | None = None
    version: int = CHECK_VERSION  # the CHECK_VERSION it was made with

    @property
    def stale(self) -> bool:
        """Made by an older version of the bot, so it may decide or say something else now."""
        return self.version < CHECK_VERSION

    @property
    def ok(self) -> bool:
        return not self.problems

    @property
    def hearted_ok(self) -> bool:
        """Usable as the Hearted chat: the bot can post there and the extra checks pass."""
        return not self.problems and not self.hearted_problems

    def to_dict(self) -> dict[str, Any]:
        return {
            "chat_id": self.chat_id, "kind": self.kind, "title": self.title,
            "status": self.status, "rights": [list(r) for r in self.rights],
            "linked_id": self.linked_id, "linked_title": self.linked_title,
            "linked_status": self.linked_status,
            "linked_rights": [list(r) for r in self.linked_rights],
            "problems": list(self.problems), "hearted_problems": list(self.hearted_problems),
            "channel_id": self.channel_id, "version": self.version,
        }

    @staticmethod
    def from_dict(data: dict[str, Any]) -> ChatCheck:
        return ChatCheck(
            data["chat_id"], data["kind"], data["title"], data["status"],
            tuple((str(a), bool(b)) for a, b in data["rights"]),
            data["linked_id"], data["linked_title"], data["linked_status"],
            tuple((str(a), bool(b)) for a, b in data["linked_rights"]),
            tuple(str(p) for p in data["problems"]),
            tuple(str(p) for p in data["hearted_problems"]) if "hearted_problems" in data
            else STALE_HEARTED,
            channel_id=data.get("channel_id"),  # absent in a check stored before it existed
            version=int(data.get("version", 1)),
        )


def make_call(token: str, http: httpx.Client, sleep: Callable[[float], None]) -> Call:
    """A function that makes one Bot API call each (see `Call`)."""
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

    return call


def check_telegram(
    token: str, chats: Iterable[ChatUse], http: httpx.Client, sleep: Callable[[float], None]
) -> None:
    """Validate the Telegram setup; raises TelegramConfigError listing what is wrong.

    Token, reachability and webhook problems abort at once; problems with chats are collected
    and reported together (the first problem of each chat).
    """
    call = make_call(token, http, sleep)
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

    by_chat = _chat_keys(chats)
    problems: list[str] = []
    for chat_id, (keys, is_target) in by_chat.items():
        result = inspect_chat(call, chat_id, bot_id, can_read_all, is_target)
        if result.problems:
            problems.append(f"chat {chat_id} ({', '.join(keys)}): {result.problems[0]}")
    if problems:
        raise TelegramConfigError(
            "Telegram setup problems:\n" + "\n".join(f"  - {p}" for p in problems)
        )
    log.info("Telegram check ok: bot @%s, %d chat(s)", username, len(by_chat))


def _int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("not an integer")
    return value


def _chat_keys(chats: Iterable[ChatUse]) -> dict[int | str, tuple[list[str], bool]]:
    """Every distinct chat -> (config keys naming it, whether the bot posts there as opposed to
    only sending warnings)."""
    found: dict[str, tuple[int | str, list[str], bool]] = {}
    for use in chats:
        _, keys, was_target = found.setdefault(str(use.chat_id), (use.chat_id, [], False))
        if use.label not in keys:
            keys.append(use.label)
        found[str(use.chat_id)] = (use.chat_id, keys, was_target or use.target)
    return {chat_id: (keys, target) for chat_id, keys, target in found.values()}


def read_bot(call: Call) -> BotInfo:
    """getMe; raises TelegramError (TelegramConfigError when Telegram cannot be reached)."""
    me = call("getMe")
    try:
        return BotInfo(
            _int(me["id"]), str(me.get("username", "")), me.get("can_read_all_group_messages") is True
        )
    except (KeyError, TypeError, AttributeError) as exc:
        raise TelegramConfigError("getMe: malformed response from Telegram") from exc


def inspect_chat(
    call: Call, chat_id: int | str, bot_id: int, can_read_all: bool, is_target: bool = True
) -> ChatCheck:
    """Look at one chat and check that the bot can post there (and, for a channel used as a
    target, read the forwarded posts in its discussion group). Problems come back in the result;
    only 'cannot reach Telegram' raises (TelegramConfigError). This is the one check, for the
    startup validation and for the chat report alike."""
    try:
        chat = call("getChat", chat_id=chat_id)
        kind = str(chat.get("type"))
        linked = chat.get("linked_chat_id")
        can_send = (chat.get("permissions") or {}).get("can_send_messages")
        title = chat_name(chat)
        reactions = chat.get("available_reactions")
    except TelegramConfigError:
        raise
    except (TelegramError, AttributeError) as exc:
        return ChatCheck(chat_id, "?", "", problems=(
            f"cannot look up the chat ({_describe(exc)}). {CHAT_HINT}",))
    if kind == "private":
        try:
            call("sendChatAction", chat_id=chat_id, action="typing")  # sends no message
        except TelegramConfigError:
            raise
        except TelegramError as exc:
            return ChatCheck(chat_id, kind, title, problems=(
                f"the bot cannot write to this private chat ({_describe(exc)}); open the bot "
                "in Telegram and press Start (or unblock it)",))
        return ChatCheck(chat_id, kind, title)
    status, rights, problem, can_delete = _inspect_member(call, chat_id, kind, bot_id, can_send)
    problems = [problem] if problem else []
    result = ChatCheck(
        chat_id, kind, title, status, rights,
        hearted_problems=_hearted_problems(can_delete, reactions),
        channel_id=linked if kind in GROUP_TYPES and _is_id(linked) else None,
    )
    if kind == "channel" and is_target and _is_id(linked):
        group = _inspect_discussion(call, chat_id, linked, bot_id, can_read_all)
        result = replace(
            result, linked_id=linked, linked_title=group.title, linked_status=group.status,
            linked_rights=group.rights,
        )
        problems += group.problems
    return replace(result, problems=tuple(problems))


def _is_id(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _hearted_problems(can_delete: bool, available: object) -> tuple[str, ...]:
    """Why the chat cannot be the Hearted chat: the bot needs the delete right (it deletes the
    Hearted copy of an item that is no longer followed) and ❤ and 💩 must be allowed reactions
    (❤ starts following, 💩 stops it). `available` is getChat's `available_reactions`: absent
    (python-telegram-bot: None) means every reaction is allowed, a list names the allowed ones."""
    problems: list[str] = []
    if not can_delete:
        problems.append(
            "the bot may not delete messages here; allow it Delete messages (an administrator "
            "right) so it can remove the copy of an item that is no longer followed.")
    if isinstance(available, list):
        allowed = {_emoji(item) for item in available}
        missing = [e for e in HEARTED_REACTIONS if e not in allowed]
        if missing:
            names = " and ".join(missing)
            problems.append(
                f"{names} {'is' if len(missing) == 1 else 'are'} not allowed as a reaction here; "
                "allow all reactions, or at least ❤ and 💩, in the chat's Reactions settings.")
    return tuple(problems)


def _emoji(reaction: object) -> str:
    """The emoji of one `ReactionType` (without the variation selector some clients add); ""
    for a custom or paid reaction."""
    if isinstance(reaction, dict) and reaction.get("type") == "emoji":
        return str(reaction.get("emoji", "")).replace("\ufe0f", "")
    return ""


def chat_name(chat: Mapping[str, Any]) -> str:
    """How a chat is called: its title, else the name of the person, else its username."""
    person = " ".join(str(chat[k]) for k in ("first_name", "last_name") if chat.get(k))
    return str(chat.get("title") or person or chat.get("username") or chat.get("id") or "?")


def _inspect_discussion(
    call: Call, channel_id: int | str, group_id: int, bot_id: int, can_read_all: bool
) -> ChatCheck:
    """The bot in the discussion group of a channel (problems in the result)."""
    where = f"discussion group {group_id} of channel {channel_id}"
    try:
        group = call("getChat", chat_id=group_id)
        kind = str(group.get("type"))
        can_send = (group.get("permissions") or {}).get("can_send_messages")
        title = chat_name(group)
    except TelegramConfigError:
        raise
    except (TelegramError, AttributeError) as exc:
        return ChatCheck(group_id, "?", "", problems=(
            f"cannot look up the {where} ({_describe(exc)}). "
            "Add the bot to the group as an administrator",))
    status, rights, problem, _ = _inspect_member(call, group_id, kind, bot_id, can_send, where)
    problems: list[str] = []
    if problem:
        problems.append(f"{problem} Add the bot to the group as an administrator.")
    elif status not in ("creator", "administrator") and not can_read_all:
        problems.append(
            f"the bot cannot see the forwarded posts of channel {channel_id} in its {where}: "
            "it is not an administrator there and privacy mode is on. Add the bot to the group "
            "as an administrator."
        )
    return ChatCheck(group_id, kind, title, status, rights, problems=tuple(problems))


def _inspect_member(
    call: Call, chat_id: int | str, kind: str, bot_id: int, group_can_send: object,
    where: str = "this chat",
) -> tuple[str, Rights, str | None, bool]:
    """The bot's membership status in a channel or group, what it may do there, what is
    wrong (None: it can post) and whether it may delete messages there."""
    try:
        member = call("getChatMember", chat_id=chat_id, user_id=bot_id)
        status = str(member.get("status"))
    except TelegramConfigError:
        raise
    except (TelegramError, AttributeError) as exc:
        return "", (), f"cannot read the bot's membership in {where} ({_describe(exc)})", False
    can_delete = status == "creator" or member.get("can_delete_messages") is True
    if kind == "channel":
        rights: Rights = tuple(
            (label, status == "creator" or member.get(key) is True)
            for label, key in CHANNEL_RIGHTS
        )
    else:
        rights = (("Send messages", _may_send(status, member, group_can_send)),)
    if status == "creator":
        return status, rights, None, can_delete
    if kind == "channel":
        if status != "administrator" or member.get("can_post_messages") is not True:
            return status, rights, (
                f"the bot is not an administrator of {where} with the Post messages right; "
                "add it as an administrator and allow it to post messages."
            ), can_delete
        return status, rights, None, can_delete
    if kind not in GROUP_TYPES:
        return status, rights, f"unsupported chat type {kind!r}", can_delete
    if status == "administrator":
        return status, rights, None, can_delete
    if status == "member":
        if group_can_send is False:
            return status, rights, (
                f"members of {where} may not send messages; make the bot an administrator "
                "or allow members to send messages."
            ), can_delete
    elif status == "restricted":
        if member.get("is_member") is not True or member.get("can_send_messages") is not True:
            return status, rights, (
                f"the bot is restricted in {where} and may not send messages; lift the "
                "restriction or make the bot an administrator."
            ), can_delete
    else:  # left, kicked, or something unknown
        return status, rights, (
            f"the bot is not a member of {where} (status: {status}); add it to the group."
        ), can_delete
    return status, rights, None, can_delete


def _may_send(status: str, member: dict[str, Any], group_can_send: object) -> bool:
    if status in ("creator", "administrator"):
        return True
    if status == "member":
        return group_can_send is not False
    if status == "restricted":
        return member.get("is_member") is True and member.get("can_send_messages") is True
    return False


def _describe(exc: Exception) -> str:
    description = getattr(exc, "description", "")
    return f"{exc}: {description}" if description else str(exc)
