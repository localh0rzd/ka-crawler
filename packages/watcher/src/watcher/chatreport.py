"""Known chats: the report the Admin chat gets when the bot is added to a channel or group, or
its rights there change (`my_chat_member` updates; ADR 0003, spec decisions 9, 11, 12, 16).

The report says what the bot is in the chat and what to fix until the checks of `tgpost.check`
pass; then it offers [Use as default chat] and [Remember]. [Ignore] asks Confirm / Cancel, then
the bot leaves the chat and forgets it. Later updates for the same chat edit the report in
place. A chat in use (by a Watch, as the default chat or as the Hearted chat) that becomes
unusable is announced to the Admin chat at once, naming the Watches; nothing is paused.

The Hearted chat (spec decision 3) is chosen among the Known chats whose check passed and whose
extra Hearted checks pass too (`ChatCheck.hearted_problems`: delete right, ❤ and 💩 allowed); the
report says why a chat fails them. It is set from the Menu (Settings) or `/hearted`. A group that
is a channel's discussion group stands for its channel (`hearted_target`; `repair_hearted` does the
same for a stored setting at start): the channel is the Hearted chat, descriptions go to the group.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from tgpost import ChatCheck, TelegramError, inspect_chat, make_call, read_bot

from .adminchat import AdminContext, Button, Dispatcher, encode_callback, keyboard
from .hub import TelegramHub
from .source import SourceControl
from .sources import SOURCES
from .state import copy_backlog
from .watchstore import GONE, HEARTED_CHAT_KEY, KnownChat, WatchStore, numeric_chat_id

log = logging.getLogger(__name__)

REPORTED_KINDS = frozenset({"channel", "group", "supergroup"})
GROUP_TYPES = ("group", "supergroup")
Inspector = Callable[[int], ChatCheck]
Lookup = Callable[[int | str], Mapping[str, Any]]  # getChat of an id or a `@name`
USERNAME = re.compile(r"@[A-Za-z][A-Za-z0-9_]{3,31}")


def make_inspector(
    token: str, http: httpx.Client, sleep: Callable[[float], None]
) -> Inspector:
    """A function that checks one chat (the checks of the startup validation, `tgpost.check`)."""
    call = make_call(token, http, sleep)

    def inspect(chat_id: int) -> ChatCheck:
        bot = read_bot(call)
        return inspect_chat(call, chat_id, bot.bot_id, bot.can_read_all_group_messages)

    return inspect


def make_lookup(token: str, http: httpx.Client, sleep: Callable[[float], None]) -> Lookup:
    """A function that resolves a chat id or `@name` with `getChat` (a TelegramError if
    Telegram refuses)."""
    call = make_call(token, http, sleep)

    def lookup(chat_ref: int | str) -> Mapping[str, Any]:
        chat = call("getChat", chat_id=chat_ref)
        if not isinstance(chat, dict):
            raise TelegramError("getChat: malformed response from Telegram")
        return chat

    return lookup


def pasted_chat(message: Mapping[str, Any]) -> int | str | None:
    """The chat a message in the Admin chat points at: the channel of a forwarded channel post
    (`forward_origin`), else the `@username` that is the whole text; None for anything else."""
    origin = message.get("forward_origin")
    if isinstance(origin, Mapping):
        chat = origin.get("chat")
        chat_id = chat.get("id") if isinstance(chat, Mapping) else None
        if origin.get("type") == "channel" and numeric_chat_id(chat_id) is not None:
            return numeric_chat_id(chat_id)
        return None
    text = str(message.get("text") or "").strip()
    return text if USERNAME.fullmatch(text) else None


def chat_label(store: WatchStore, chat_id: int | str) -> str:
    """How a Watch's `chat_id` is shown: the title of the Known chat, else the id as it is."""
    number = numeric_chat_id(chat_id)
    known = store.known_chat(number) if number is not None else None
    return known.title if known is not None else str(chat_id)


@dataclass(frozen=True)
class Resolved:
    """A channel or group found with getChat."""

    chat: Mapping[str, Any]
    chat_id: int


@dataclass(frozen=True)
class NotFound:
    """getChat could not find the chat (or resolving is not available): Telegram's detail."""

    detail: str


@dataclass(frozen=True)
class WrongKind:
    """The chat exists but is not a channel or group: its type."""

    kind: Any


def resolve_chat(lookup: Lookup | None, chat_ref: int | str) -> Resolved | NotFound | WrongKind:
    """getChat of an id or `@name`, and whether it is a channel or group."""
    try:
        if lookup is None:
            raise TelegramError("resolving chats is not available")
        chat = lookup(chat_ref)
    except TelegramError as exc:
        return NotFound(getattr(exc, "description", "") or str(exc))
    chat_id = chat.get("id")
    if chat.get("type") not in REPORTED_KINDS or not isinstance(chat_id, int):
        return WrongKind(chat.get("type"))
    return Resolved(chat, chat_id)


def resolve_username(ctx: AdminContext, watch: dict[str, Any], refusal: str) -> bool:
    """Replace a `chat_id: "@username"` of `watch` by the numeric id of that channel or group
    (getChat). Anything else is left to the parser. False, after telling the user why, when it
    cannot be resolved: the caller saves nothing."""
    value = watch.get("chat_id")
    if not isinstance(value, str) or not USERNAME.fullmatch(value.strip()):
        return True
    name = value.strip()
    found = resolve_chat(ctx.lookup, name)
    if isinstance(found, NotFound):
        ctx.say(f"{refusal}: chat_id {name}: I can't find that chat ({found.detail}). Check the "
                "spelling, or use the numeric id.")
        return False
    if isinstance(found, WrongKind):
        ctx.say(f"{refusal}: chat_id {name} is not a channel or group (it is a "
                f"{found.kind}): only channels and groups can be Known chats.")
        return False
    watch["chat_id"] = found.chat_id
    return True


@dataclass(frozen=True)
class WatchesInChat:
    """What uses a chat: the Watches that name it, or follow the default chat when it is the
    default, and whether it is the default chat or the Hearted chat."""

    watches: tuple[str, ...] = ()
    default: bool = False
    hearted: bool = False  # it is the Hearted chat

    def __bool__(self) -> bool:
        return bool(self.watches) or self.default or self.hearted


def users_of(store: WatchStore, chat_id: int, username: str | None = None) -> WatchesInChat:
    """The Watches that post to `chat_id` (a Watch without `chat_id` follows the default chat,
    else the Admin chat), of every Source, switched off or not, paused Watches too, and whether
    it is the default chat or the Hearted chat."""
    default = store.default_chat_id()
    admin = numeric_chat_id(store.chat_settings().get("admin_chat_id"))
    follows = default if default is not None else admin
    names: list[str] = []
    for source, section in store.all_sections().items():
        for watch in section[SOURCES[source].watch_key]:
            ref = watch.get("chat_id")
            if ref is None:
                hit = follows == chat_id
            else:
                number = numeric_chat_id(ref)
                hit = number == chat_id or (
                    number is None and username is not None
                    and str(ref).lower() == f"@{username}".lower())
            if hit and str(watch["name"]) not in names:
                names.append(str(watch["name"]))
    hearted = store.hearted_chat()
    return WatchesInChat(
        tuple(names), default == chat_id, hearted is not None and hearted.chat_id == chat_id)


def chats_in_use(store: WatchStore) -> list[int | str]:
    """Every chat a Watch, the default chat or the Hearted chat points at (a number or an
    `@name`), in first-seen order. Watches without `chat_id` add nothing: they follow the
    default chat (or the Admin chat)."""
    refs: list[int | str] = []
    settings = store.chat_settings()
    for ref in (settings.get("default_chat_id"), settings.get(HEARTED_CHAT_KEY)):
        if ref is not None and ref not in refs:
            refs.append(ref)
    for source, section in store.all_sections().items():
        for watch in section[SOURCES[source].watch_key]:
            ref = watch.get("chat_id")
            if ref is not None and ref not in refs:
                refs.append(ref)
    return refs


# ---- the report text -------------------------------------------------------------------------
def _yes(value: bool) -> str:
    return "yes" if value else "no"


def _header(known: KnownChat) -> str:
    kind = "Channel" if known.check.kind == "channel" else "Group"
    return f'{kind} "{known.title}" (id {known.chat_id})'


def _linked_group(check: ChatCheck) -> str:
    """The discussion group of a channel as `"title" (id N)`."""
    name = f'"{check.linked_title}" ' if check.linked_title else ""
    return f"{name}(id {check.linked_id})"


def render(
    known: KnownChat, *, is_default: bool, gone: bool = False, is_hearted: bool = False
) -> tuple[str, list[list[Button]]]:
    """The report of a Known chat: text and button rows."""
    check = known.check
    lines = [_header(known)]
    if gone:
        lines.append("The bot is no longer in this chat.")
    elif check.status:
        lines.append(f"Bot: {check.status}")
    elif check.kind == "?":
        lines.append("Bot: unknown (the chat could not be looked up)")
    lines += [f"  {label}: {_yes(on)}" for label, on in check.rights]
    if check.linked_id is not None:
        lines.append(f"Discussion group: {_linked_group(check)}")
        lines.append(f"Bot there: {check.linked_status or 'unknown'}")
        lines += [f"  {label}: {_yes(on)}" for label, on in check.linked_rights]
    elif check.kind == "channel":
        lines.append("Discussion group: none linked (descriptions are posted in the channel)")
    lines.append("")
    if check.problems:
        lines.append("Not usable yet. To fix:")
        lines += [f"- {p}" for p in check.problems]
    else:
        lines.append("Ready: the bot can post here.")
        if check.kind == "channel" and not all(on for _, on in check.rights):
            lines.append("Also allow Edit messages and Delete messages: without them the bot "
                         "cannot update or remove its Posts.")
        if is_default:
            lines.append("This is the default chat.")
        elif known.remembered:
            lines.append("Remembered.")
        lines += _hearted_lines(known, is_hearted)
    row: list[Button] = []
    if check.ok:
        if not is_default:
            row.append(("Use as default chat", encode_callback("chatdef", str(known.chat_id))))
            if not known.remembered:
                row.append(("Remember", encode_callback("chatmem", str(known.chat_id))))
    if not gone:
        row.append(("Ignore", encode_callback("chatign", str(known.chat_id))))
    return "\n".join(lines), [row] if row else []


def _hearted_lines(known: KnownChat, is_hearted: bool) -> list[str]:
    """What the report says about the Hearted chat: that this is it, or why it cannot be."""
    if is_hearted:
        lines = ["This is the Hearted chat."]
    else:
        lines = []
    if known.check.hearted_problems:
        lines.append("Can't be the Hearted chat yet. To fix:" if not is_hearted
                     else "The Hearted chat needs more. To fix:")
        lines += [f"- {p}" for p in known.check.hearted_problems]
    return lines


def _use_phrase(users: WatchesInChat) -> str:
    parts = ([f"Watches {', '.join(users.watches)}"] if users.watches else []) \
        + (["the default chat"] if users.default else []) \
        + (["the Hearted chat"] if users.hearted else [])
    return " and ".join(parts)


def refuse_in_use(ctx: AdminContext, known: KnownChat, action: str) -> bool:
    """True, after saying so, when a Watch, the default chat or the Hearted chat uses the chat:
    it can be neither forgotten nor ignored (the bot would leave) until they point elsewhere."""
    users = users_of(ctx.store, known.chat_id)
    if not users:
        return False
    ctx.say(f'Can\'t {action} "{known.title}": {_use_phrase(users)} use it. Point them at '
            "another chat (or set another default chat or Hearted chat, or unset the Hearted chat) first.")
    ctx.answer("In use.")
    return True


def render_entry(known: KnownChat, users: WatchesInChat) -> tuple[str, list[list[Button]]]:
    """One chat of the `/chats` list: what it is, whether it is usable, what uses it, and the
    buttons [Set default] (usable chats that are not the default) and [Forget]."""
    check = known.check
    lines = [_header(known)]
    if known.gone:
        lines.append("Rights: the bot is no longer in this chat.")
    elif check.ok:
        lines.append("Rights: ready, the bot can post here.")
    else:
        lines.append("Rights: Not usable yet. To fix:")
        lines += [f"- {p}" for p in check.problems]
    if check.linked_id is not None:
        lines.append(f"Discussion group: {_linked_group(check)}, bot there: "
                     f"{check.linked_status or 'unknown'}")
    elif check.kind == "channel":
        lines.append("Discussion group: none linked")
    if users.watches:
        lines.append(f"Used by: {', '.join(users.watches)}")
    if users.default:
        lines.append("This is the default chat.")
    if users.hearted:
        lines.append("This is the Hearted chat.")
    row: list[Button] = []
    if known.usable and not users.default:
        row.append(("Set default", encode_callback("chatset", str(known.chat_id))))
    row.append(("Forget", encode_callback("chatforget", str(known.chat_id))))
    return "\n".join(lines), [row]


def _warning(known: KnownChat, users: WatchesInChat, changed: ChatCheck | None = None) -> str:
    """The warning for a chat in use that became unusable. `changed`: the discussion group
    whose change made the channel `known` unusable."""
    check = known.check
    if changed is None:
        gone, where = known.gone, check.title
    else:
        gone = changed.status in GONE
        where = f"{changed.title} (the discussion group of {check.title})"
    subjects: list[str] = []
    if users.watches:
        subjects.append(f"Watch{'es' if len(users.watches) > 1 else ''} {', '.join(users.watches)}")
    if users.default:
        subjects.append("the default chat")
    if users.hearted:
        subjects.append("the Hearted chat")
    head = "Removed from" if gone else "Lost rights in"
    text = f"{head} {where}: {' and '.join(subjects)} can't post."
    fixes = [*check.problems, *(check.hearted_problems if users.hearted else ())]
    if fixes:
        text += "\nTo fix:\n" + "\n".join(f"- {p}" for p in fixes)
    return text


# ---- the reporter ----------------------------------------------------------------------------
class ChatReporter:
    """Turns `my_chat_member` updates into reports and warnings in the Admin chat."""

    def __init__(
        self, hub: TelegramHub, inspect: Inspector, lookup: Lookup | None = None
    ) -> None:
        self._hub, self._inspect, self._lookup = hub, inspect, lookup

    @property
    def lookup(self) -> Lookup | None:
        return self._lookup

    def report_pasted(self, store: WatchStore, admin: int, chat_ref: int | str) -> None:
        """The `@username` or forwarded channel post an admin pasted: resolve it with getChat
        and show the report of 04 (checked now, the existing report edited in place). A chat
        that cannot be resolved or is not a channel or group is answered with why."""
        name = chat_ref if isinstance(chat_ref, str) else "that chat"
        found = resolve_chat(self._lookup, chat_ref)
        if isinstance(found, NotFound):
            self._tell(admin, f"I can't find {name}: {found.detail}. Check the spelling. A "
                       "private channel has no @username: forward one of its posts here instead.")
            return
        if isinstance(found, WrongKind):
            self._tell(admin, f"{name} is not a channel or group (it is a {found.kind}): only "
                       "channels and groups can be Known chats.")
            return
        chat, chat_id = found.chat, found.chat_id
        if chat_id == admin:
            self._tell(admin, "That is this chat, the Admin chat. Name a channel or group.")
            return
        title = str(chat.get("title") or chat.get("username") or chat_id)
        result = self._check(chat_id, str(chat.get("type")), title)
        store.save_known_chat(chat_id, result)
        known = store.known_chat(chat_id)
        assert known is not None
        self._publish(store, admin, known, gone=False)

    def _tell(self, admin: int, text: str) -> None:
        try:
            self._hub.send_message(admin, text)
        except TelegramError as exc:
            log.error("could not answer the Admin chat: %s (%s)", text, exc)

    def on_my_chat_member(
        self, store: WatchStore, admin: int | None, event: Mapping[str, Any]
    ) -> None:
        chat = event.get("chat") or {}
        chat_id, kind = chat.get("id"), chat.get("type")
        if not isinstance(chat_id, int) or isinstance(chat_id, bool) or kind not in REPORTED_KINDS:
            log.debug("ignored a my_chat_member update from chat %s (%s)", chat_id, kind)
            return
        if chat_id == admin:
            return  # the Admin chat is not a Known chat; claiming it is its own business
        status = str((event.get("new_chat_member") or {}).get("status"))
        username = chat.get("username")
        previous = store.known_chat(chat_id)
        if status in GONE:
            result = ChatCheck(chat_id, str(kind), str(chat.get("title") or chat_id), status,
                               problems=(f"the bot is not a member of this chat (status: "
                                         f"{status}); add it again.",))
        else:
            result = self._check(chat_id, str(kind), str(chat.get("title") or chat_id))
        self._update(store, admin, chat_id, result, previous, username)
        for channel in store.known_chats_linked_to(chat_id):  # its discussion group changed
            if channel.chat_id == chat_id:
                continue
            fresh = self._check(channel.chat_id, channel.check.kind, channel.title)
            self._update(store, admin, channel.chat_id, fresh, channel, None, changed=result)

    def check_chat(self, chat_id: int, kind: str, title: str) -> ChatCheck:
        """Check a chat now; a check that could not run is a result with a problem (`kind`
        and `title` are what it then says about the chat)."""
        return self._check(chat_id, kind, title)

    def _check(self, chat_id: int, kind: str, title: str) -> ChatCheck:
        try:
            return self._inspect(chat_id)
        except TelegramError as exc:
            log.warning("could not check chat %s: %s", chat_id, exc)
            return ChatCheck(chat_id, kind, title, problems=(
                f"the check could not run ({exc}); it is repeated when the bot's rights "
                "there change.",))

    def report_unreported(self, store: WatchStore, admin: int) -> None:
        """Right after a claim: report every Known chat that has no report message in the new
        Admin chat yet (chats the bot was added to before there was one), checked afresh."""
        for known in store.known_chats():
            if known.chat_id == admin or known.report_chat_id == admin:
                continue
            if not known.gone:
                store.save_known_chat(
                    known.chat_id, self._check(known.chat_id, known.check.kind, known.title))
                known = store.known_chat(known.chat_id) or known
            self._publish(store, admin, known)

    def recheck_stale(self, store: WatchStore, admin: int) -> None:
        """At the start: every Known chat whose stored check was made by an older version of
        the bot (`CHECK_VERSION`) is checked afresh, stored and its report edited. Chats the bot
        left are left alone."""
        for known in store.known_chats():
            if known.gone or not known.check.stale or known.chat_id == admin:
                continue
            store.save_known_chat(
                known.chat_id, self._check(known.chat_id, known.check.kind, known.title))
            self._publish(store, admin, store.known_chat(known.chat_id) or known)

    def report_in_use(self, store: WatchStore, admin: int) -> None:
        """Chats in use that are not Known chats (set by id, before the bot
        learned of chats from `my_chat_member`): resolved with getChat, checked, stored and
        reported, so `/chats` lists every chat the bot posts to. One that cannot be resolved
        stays unknown and is tried again at the next start."""
        for ref in chats_in_use(store):
            number = numeric_chat_id(ref)
            if number == admin or (number is not None and store.known_chat(number) is not None):
                continue
            ensure_known(store, self._hub, admin, self._lookup, self.check_chat, ref)

    def repair_hearted(self, store: WatchStore, admin: int, control: SourceControl) -> None:
        """At the start: a Hearted chat that is a channel's discussion group (set before the
        channel could be chosen, or chosen as the group) is checked afresh, as the stored check
        predates the channel it records. If the channel can be the Hearted chat, the setting
        moves to it, the Sources copy the Hearted items there and the Admin chat is told in
        one message; if not, the setting stays and the Admin chat is warned why."""
        hearted = store.hearted_chat()
        group = store.known_chat(hearted.chat_id) if hearted is not None else None
        if group is None or group.check.kind not in GROUP_TYPES or group.gone:
            return
        store.save_known_chat(
            group.chat_id, self._check(group.chat_id, group.check.kind, group.title))
        group = store.known_chat(group.chat_id) or group
        if group.check.channel_id is None:
            return
        channel, refusal = _channel_of(store, self._hub, admin, self._lookup, self.check_chat, group)
        if channel is None or refusal is not None:
            self._warn(admin, f'The Hearted chat "{group.title}" is the discussion group of a '
                       "channel, so Hearted items are copied into the group only, without a "
                       f"caption in the channel. {refusal}")
            return
        store.set_chat_setting(HEARTED_CHAT_KEY, channel.chat_id)
        store.set_remembered(channel.chat_id)
        control.chats_changed()
        control.copy_hearted()
        for shown in (group, channel):
            self._publish(store, admin, store.known_chat(shown.chat_id) or shown)
        self._tell(admin, f'The Hearted chat was the discussion group "{group.title}"; it is now '
                   f'its channel "{channel.title}": each Hearted item is posted there with its '
                   "caption, its description as a comment in the group. The Hearted items are "
                   "being copied into the channel; the copies already in the group stay as they "
                   "are.")

    def _update(
        self, store: WatchStore, admin: int | None, chat_id: int, result: ChatCheck,
        previous: KnownChat | None, username: str | None, *, changed: ChatCheck | None = None,
    ) -> None:
        gone = result.status in GONE
        if previous is None and gone:
            known = None  # never reported: nothing to edit
        else:
            store.save_known_chat(chat_id, result)
            known = store.known_chat(chat_id)
            assert known is not None
            if admin is not None:  # before the first claim: stored, reported after it
                self._publish(store, admin, known)
        if admin is None:
            return
        users = users_of(store, chat_id, username)
        lost = not result.ok and (previous is None or previous.usable)
        hearted_lost = users.hearted and not result.hearted_ok and (
            previous is None or previous.hearted_usable)
        affected = WatchesInChat(
            users.watches if lost else (), users.default and lost, hearted_lost)
        if affected:
            shown = known or KnownChat(chat_id, result)
            self._warn(admin, _warning(shown, affected, changed))

    def _publish(
        self, store: WatchStore, admin: int, known: KnownChat, *, gone: bool | None = None
    ) -> None:
        """Send the report, or edit it in place when it is already in the Admin chat.
        `gone`: the bot left the chat (default: the stored status says so)."""
        text, rows = render(known, is_default=store.default_chat_id() == known.chat_id,
                            gone=known.gone if gone is None else gone,
                            is_hearted=is_hearted_chat(store, known.chat_id))
        send_or_edit(self._hub, store, admin, known, text, rows)

    def _warn(self, admin: int, text: str) -> None:
        try:
            self._hub.send_warning(admin, text)
        except TelegramError as exc:
            log.error("could not tell the Admin chat: %s (%s)", text, exc)


def send_or_edit(
    hub: TelegramHub, store: WatchStore, admin: int, known: KnownChat, text: str,
    rows: Sequence[Sequence[Button]], message_id: int | None = None,
) -> None:
    """Show the report in the Admin chat: edit its message in place (the stored one, or
    `message_id` when a button was pressed on it), else send it and remember where it is."""
    markup = keyboard(rows)
    edit_id = message_id
    if edit_id is None and known.report_chat_id == admin:
        edit_id = known.report_message_id
    try:
        if edit_id is not None and hub.edit_message_text(admin, edit_id, text, reply_markup=markup):
            if (known.report_chat_id, known.report_message_id) != (admin, edit_id):
                store.set_report_message(known.chat_id, admin, edit_id)
            return
        sent = hub.send_message(admin, text, reply_markup=markup)
    except TelegramError as exc:
        log.warning("could not report chat %s to the Admin chat: %s", known.chat_id, exc)
        return
    if sent is not None:
        store.set_report_message(known.chat_id, admin, sent)


# ---- the buttons -----------------------------------------------------------------------------
def apply_default(
    ctx: AdminContext, known: KnownChat, show: Callable[[KnownChat], None]
) -> None:
    """Store `known` (usable) as the default chat: the Watches without a `chat_id` follow it
    from their next cycle. `show` redraws the chat that was pressed; then the report of the chat
    it replaced is refreshed."""
    old = ctx.store.default_chat_id()
    ctx.store.set_chat_setting("default_chat_id", known.chat_id)
    ctx.store.set_remembered(known.chat_id)
    ctx.control.chats_changed()
    refreshed = ctx.store.known_chat(known.chat_id)
    assert refreshed is not None
    show(refreshed)
    previous = ctx.store.known_chat(old) if old is not None and old != known.chat_id else None
    if previous is not None and previous.report_chat_id == ctx.chat_id:
        text, rows = render(previous, is_default=False, gone=previous.gone,
                            is_hearted=is_hearted_chat(ctx.store, previous.chat_id))
        send_or_edit(ctx.hub, ctx.store, ctx.chat_id, previous, text, rows)


def is_hearted_chat(store: WatchStore, chat_id: int) -> bool:
    hearted = store.hearted_chat()
    return hearted is not None and hearted.chat_id == chat_id


def hearted_refusal(known: KnownChat) -> str | None:
    """Why the chat cannot be the Hearted chat (None: it can): the check of the chat itself
    first, then the extra Hearted checks."""
    if known.gone:
        return "the bot is no longer in this chat."
    if not known.usable:
        return "it is not usable yet: " + " ".join(known.check.problems)
    if known.check.hearted_problems:
        return " ".join(known.check.hearted_problems)
    return None


def ensure_known(
    store: WatchStore, hub: TelegramHub, admin: int, lookup: Lookup | None,
    check: Callable[[int, str, str], ChatCheck], ref: int | str,
) -> KnownChat | None:
    """The Known chat of `ref` (an id or `@name`): the stored one, else resolved with getChat,
    checked, stored and reported in the Admin chat. None when it cannot be resolved (or is the
    Admin chat)."""
    number = numeric_chat_id(ref)
    known = store.known_chat(number) if number is not None else None
    if known is not None:
        return known
    found = resolve_chat(lookup, ref)
    if isinstance(found, NotFound | WrongKind):
        log.info("chat %s cannot be reported as a Known chat: %s", ref,
                 found.detail if isinstance(found, NotFound) else found.kind)
        return None
    chat, chat_id = found.chat, found.chat_id
    if chat_id == admin:
        return None
    known = store.known_chat(chat_id)
    if known is not None:
        return known
    title = str(chat.get("title") or chat.get("username") or chat_id)
    store.save_known_chat(chat_id, check(chat_id, str(chat.get("type")), title))
    known = store.known_chat(chat_id)
    assert known is not None
    text, rows = render(known, is_default=store.default_chat_id() == chat_id, gone=known.gone,
                        is_hearted=is_hearted_chat(store, chat_id))
    send_or_edit(hub, store, admin, known, text, rows)
    return known


def _channel_of(
    store: WatchStore, hub: TelegramHub, admin: int, lookup: Lookup | None,
    check: Callable[[int, str, str], ChatCheck], group: KnownChat,
) -> tuple[KnownChat | None, str | None]:
    """The channel `group` is the discussion group of (a Known chat, checked now when it was
    not) and why it cannot be the Hearted chat (None: it can)."""
    channel_id = group.check.channel_id
    assert channel_id is not None
    channel = store.known_chat(channel_id)
    if channel is not None and not channel.gone:  # its stored check may be old: look again
        store.save_known_chat(channel_id, check(channel_id, channel.check.kind, channel.title))
        channel = store.known_chat(channel_id)
    else:
        channel = ensure_known(store, hub, admin, lookup, check, channel_id)
    if channel is None:
        return None, (f"it is the discussion group of the channel {channel_id}, which can't be "
                      "looked up; add the bot to the channel as an administrator.")
    reason = hearted_refusal(channel)
    if reason is None:
        return channel, None
    return channel, f'it is the discussion group of the channel "{channel.title}", which can\'t be it: {reason}'


def hearted_target(ctx: AdminContext, known: KnownChat) -> tuple[KnownChat, str | None]:
    """What choosing `known` as the Hearted chat means: (the chat to store, why not). A group
    that is a channel's discussion group stands for its channel (captions go there, descriptions
    as comments in the group), so the channel is returned and checked; the group is checked
    afresh first, as its stored check may predate the channel it records. Anything else is
    itself."""
    if known.check.kind in GROUP_TYPES and not known.gone and ctx.check is not None:
        ctx.store.save_known_chat(known.chat_id, ctx.check(known.chat_id, known.check.kind, known.title))
        known = ctx.store.known_chat(known.chat_id) or known
    if known.check.channel_id is None:
        return known, hearted_refusal(known)
    channel, refusal = _channel_of(ctx.store, ctx.hub, ctx.chat_id, ctx.lookup, _checker(ctx), known)
    return channel or known, refusal


def _checker(ctx: AdminContext) -> Callable[[int, str, str], ChatCheck]:
    if ctx.check is not None:
        return ctx.check
    return lambda chat_id, kind, title: ChatCheck(chat_id, kind, title, problems=(
        "the check is not available here.",))


def hearted_set_text(group: KnownChat, target: KnownChat) -> str:
    """The answer for a Hearted chat that was set: which chat, and for a channel chosen through
    its discussion group, where the descriptions go."""
    if target.chat_id == group.chat_id:
        return f'Hearted chat set to "{target.title}".'
    return (f'"{group.title}" is the discussion group of the channel "{target.title}": Hearted '
            f'chat set to the channel "{target.title}". Each item\'s caption is posted there, '
            f'its description as a comment in "{group.title}".')


def apply_hearted(ctx: AdminContext, known: KnownChat | None) -> str:
    """Store `known` (it passed `hearted_refusal`) as the Hearted chat, or unset it (None). The
    reports of the chat that was the Hearted chat and of the new one are refreshed. The Sources
    copy the Hearted items into a new Hearted chat from their next turn (paced like any other
    send); nothing is posted to it here. Returns what the Admin chat's answer adds: how many
    items will be copied, or that Change notices reply to the originals again."""
    old = ctx.store.hearted_chat()
    ctx.store.set_chat_setting(HEARTED_CHAT_KEY, known.chat_id if known is not None else None)
    if known is not None:
        ctx.store.set_remembered(known.chat_id)
    backlog = copy_backlog(ctx.store.path, known.chat_id) if known is not None else 0
    ctx.control.chats_changed()
    if known is not None:
        ctx.control.copy_hearted()
    changed = [old.chat_id if old else None, known.chat_id if known else None]
    for chat_id in dict.fromkeys(c for c in changed if c is not None):  # the old one first
        shown = ctx.store.known_chat(chat_id)
        if shown is not None and shown.report_chat_id == ctx.chat_id:
            text, rows = render(
                shown, is_default=ctx.store.default_chat_id() == chat_id, gone=shown.gone,
                is_hearted=is_hearted_chat(ctx.store, chat_id))
            send_or_edit(ctx.hub, ctx.store, ctx.chat_id, shown, text, rows)
    if known is None:
        return "Change notices reply to the original Posts again; the copies in the former Hearted chat stay untouched."
    if backlog == 0:
        return "No Hearted items to copy yet; a Hearted item is copied as soon as it is Hearted."
    return (f"{backlog} Hearted item{' is' if backlog == 1 else 's are'} being copied into it, "
            "one by one." + (" The copies in the former Hearted chat stay as they are, "
                             "untouched." if old is not None and old.chat_id != known.chat_id else ""))


def find_known(store: WatchStore, ref: str) -> KnownChat | None:
    """A Known chat by its id, else by its title (exactly one, ignoring case)."""
    ref = ref.strip()
    if re.fullmatch(r"-?\d+", ref):
        return store.known_chat(int(ref))
    named = [k for k in store.known_chats() if k.title.casefold() == ref.casefold()]
    return named[0] if len(named) == 1 else None


def show_entry(ctx: AdminContext, known: KnownChat, message_id: int | None) -> None:
    text, rows = render_entry(known, users_of(ctx.store, known.chat_id))
    if message_id is None or not ctx.hub.edit_message_text(
            ctx.chat_id, message_id, text, reply_markup=keyboard(rows)):
        ctx.say(text, buttons=rows)


def list_chats(ctx: AdminContext) -> None:
    """`/chats`: one message per Known chat, each with its own buttons. The list before it is
    retired first; the new one is retired in turn by the next list, a new Menu message or a Menu
    screen edited in place (not by the buttons on its entries, which edit the entry)."""
    ctx.retire_chat_list()
    chats = ctx.store.known_chats()
    if not chats:
        ctx.say("No known chats yet. /addchat explains how to add the bot to a channel or group.")
        return
    for known in chats:
        text, rows = render_entry(known, users_of(ctx.store, known.chat_id))
        sent = ctx.say(text, buttons=rows)
        if sent is not None:
            ctx.prompts.chat_list.append(sent)


def register_callbacks(d: Dispatcher) -> None:
    """The buttons of a chat report: chatdef, chatmem, chatign (asks), chatleave, chatno."""

    def show(ctx: AdminContext, known: KnownChat, message_id: int | None = None) -> None:
        text, rows = render(known, is_default=ctx.store.default_chat_id() == known.chat_id,
                            gone=known.gone, is_hearted=is_hearted_chat(ctx.store, known.chat_id))
        send_or_edit(ctx.hub, ctx.store, ctx.chat_id, known, text, rows, message_id)

    def find(ctx: AdminContext, args: Sequence[str]) -> KnownChat | None:
        known = ctx.store.known_chat(int(args[0])) if args and re.fullmatch(r"-?\d+", args[0]) \
            else None
        if known is None:
            ctx.say("I don't know that chat any more. Add the bot to it again to get a new report.")
        return known

    def not_usable(ctx: AdminContext, known: KnownChat) -> bool:
        """True, after saying so, when the chat cannot be the default chat or remembered yet."""
        if known.usable:
            return False
        ctx.answer("Not usable yet: fix what the report lists first.")
        return True

    @d.callback("chatdef")
    def _default(ctx: AdminContext, args: Sequence[str]) -> None:
        known = find(ctx, args)
        if known is None:
            return
        if not_usable(ctx, known):
            return
        apply_default(ctx, known, lambda fresh: show(ctx, fresh, ctx.message_id))
        ctx.answer("Default chat set.")

    @d.callback("chatset")
    def _set_from_list(ctx: AdminContext, args: Sequence[str]) -> None:
        known = find(ctx, args)
        if known is None:
            return
        if not_usable(ctx, known):
            return
        apply_default(ctx, known, lambda fresh: show_entry(ctx, fresh, ctx.message_id))
        ctx.answer("Default chat set.")

    @d.callback("chatforget")
    def _forget(ctx: AdminContext, args: Sequence[str]) -> None:
        known = find(ctx, args)
        if known is None:
            return
        if refuse_in_use(ctx, known, "forget"):
            return
        ctx.store.forget_known_chat(known.chat_id)
        note = f'Forgot "{known.title}". The bot is still in the chat.'
        if ctx.message_id is None or not ctx.hub.edit_message_text(
                ctx.chat_id, ctx.message_id, note, reply_markup=keyboard([])):
            ctx.say(note)
        ctx.answer("Forgotten.")

    @d.callback("chatmem")
    def _remember(ctx: AdminContext, args: Sequence[str]) -> None:
        known = find(ctx, args)
        if known is None:
            return
        if not_usable(ctx, known):
            return
        ctx.store.set_remembered(known.chat_id)
        refreshed = ctx.store.known_chat(known.chat_id)
        assert refreshed is not None
        show(ctx, refreshed, ctx.message_id)
        ctx.answer("Remembered.")

    @d.callback("chatign")
    def _ignore(ctx: AdminContext, args: Sequence[str]) -> None:
        known = find(ctx, args)
        if known is None:
            return
        if refuse_in_use(ctx, known, "ignore"):
            return
        text = f'Leave "{known.title}" and forget it? The bot leaves the chat.'
        markup = [[("Confirm", encode_callback("chatleave", str(known.chat_id))),
                   ("Cancel", encode_callback("chatno", str(known.chat_id)))]]
        send_or_edit(ctx.hub, ctx.store, ctx.chat_id, known, text, markup, ctx.message_id)

    @d.callback("chatno")
    def _cancel(ctx: AdminContext, args: Sequence[str]) -> None:
        known = find(ctx, args)
        if known is not None:
            show(ctx, known, ctx.message_id)

    @d.callback("chatleave")
    def _leave(ctx: AdminContext, args: Sequence[str]) -> None:
        known = find(ctx, args)
        if known is None or refuse_in_use(ctx, known, "ignore"):  # it may be in use by now
            return
        note = f'Left "{known.title}" and forgot it.'
        try:
            ctx.hub.leave_chat(known.chat_id)
        except TelegramError as exc:
            note = (f'Forgot "{known.title}", but leaving it failed ({exc}); remove the bot '
                    "from the chat yourself.")
        ctx.store.forget_known_chat(known.chat_id)
        if ctx.message_id is None or not ctx.hub.edit_message_text(
                ctx.chat_id, ctx.message_id, note):
            ctx.say(note)
