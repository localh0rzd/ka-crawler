"""Known chats: the report the Admin chat gets when the bot is added to a channel or group, or
its rights there change (`my_chat_member` updates; ADR 0003, spec decisions 9, 11, 12, 16).

The report says what the bot is in the chat and what to fix until the checks of `tgpost.check`
pass; then it offers [Use as default chat] and [Remember]. [Ignore] asks Confirm / Cancel, then
the bot leaves the chat and forgets it. Later updates for the same chat edit the report in
place. A chat in use (by a Watch or as the default chat) that becomes unusable is announced to
the Admin chat at once, naming the Watches; nothing is paused.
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
from .watchstore import KnownChat, WatchStore

log = logging.getLogger(__name__)

REPORTED_KINDS = frozenset({"channel", "group", "supergroup"})
GONE = frozenset({"left", "kicked"})
Inspector = Callable[[int], ChatCheck]
Lookup = Callable[[int | str], Mapping[str, Any]]  # getChat of an id or a `@name`
USERNAME = re.compile(r"@[A-Za-z][A-Za-z0-9_]{3,31}")


def numeric_chat_id(value: int | str | None) -> int | None:
    """The number of a chat id as Telegram reports it in updates: a number, or a string of
    digits as a quoted YAML value gives (`"-100123"`). A `@name` has none."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip())
    return None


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

    def lookup(target: int | str) -> Mapping[str, Any]:
        chat = call("getChat", chat_id=target)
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


def resolve_username(ctx: AdminContext, watch: dict[str, Any], refusal: str) -> bool:
    """Replace a `chat_id: "@username"` of `watch` by the numeric id of that channel or group
    (getChat). Anything else is left to the parser. False, after telling the user why, when it
    cannot be resolved: the caller saves nothing."""
    value = watch.get("chat_id")
    if not isinstance(value, str) or not USERNAME.fullmatch(value.strip()):
        return True
    name = value.strip()
    try:
        if ctx.lookup is None:
            raise TelegramError("resolving chats is not available")
        chat = ctx.lookup(name)
    except TelegramError as exc:
        detail = getattr(exc, "description", "") or str(exc)
        ctx.say(f"{refusal}: chat_id {name}: I can't find that chat ({detail}). Check the "
                "spelling, or use the numeric id.")
        return False
    chat_id = chat.get("id")
    if chat.get("type") not in REPORTED_KINDS or not isinstance(chat_id, int):
        ctx.say(f"{refusal}: chat_id {name} is not a channel or group (it is a "
                f"{chat.get('type')}): only channels and groups can be posting targets.")
        return False
    watch["chat_id"] = chat_id
    return True


@dataclass(frozen=True)
class Users:
    """What posts into a chat: the Watches that name it, or follow the default chat when it is
    the default."""

    watches: tuple[str, ...] = ()
    default: bool = False

    def __bool__(self) -> bool:
        return bool(self.watches) or self.default


def users_of(store: WatchStore, chat_id: int, username: str | None = None) -> Users:
    """The Watches that post to `chat_id` (a Watch without `chat_id` follows the default chat,
    else the Admin chat), of every Source, switched off or not, paused Watches too, and whether
    it is the default chat."""
    settings = store.chat_settings()
    default = numeric_chat_id(settings.get("default_chat_id"))
    admin = numeric_chat_id(settings.get("admin_chat_id"))
    follows = default if default is not None else admin
    names: list[str] = []
    for section in store.all_sections().values():
        for key, value in section.items():
            if not isinstance(value, list) or not value or not isinstance(value[0], dict):
                continue
            for watch in value:
                target = watch.get("chat_id")
                if target is None:
                    hit = follows == chat_id
                else:
                    number = numeric_chat_id(target)
                    hit = number == chat_id or (
                        number is None and username is not None
                        and str(target).lower() == f"@{username}".lower())
                if hit and str(watch["name"]) not in names:
                    names.append(str(watch["name"]))
    return Users(tuple(names), default == chat_id)


# ---- the report text -------------------------------------------------------------------------
def _yes(value: bool) -> str:
    return "yes" if value else "no"


def render(known: KnownChat, *, is_default: bool, gone: bool = False) -> tuple[str, list[list[Button]]]:
    """The report of a Known chat: text and button rows."""
    check = known.check
    kind = "Channel" if check.kind == "channel" else "Group"
    lines = [f'{kind} "{check.title}" (id {known.chat_id})']
    if gone:
        lines.append("The bot is no longer in this chat.")
    elif check.status:
        lines.append(f"Bot: {check.status}")
    elif check.kind == "?":
        lines.append("Bot: unknown (the chat could not be looked up)")
    lines += [f"  {label}: {_yes(on)}" for label, on in check.rights]
    if check.linked_id is not None:
        name = f'"{check.linked_title}" ' if check.linked_title else ""
        lines.append(f"Discussion group: {name}(id {check.linked_id})")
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
    row: list[Button] = []
    if check.ok:
        if not is_default:
            row.append(("Use as default chat", encode_callback("chatdef", str(known.chat_id))))
            if not known.remembered:
                row.append(("Remember", encode_callback("chatmem", str(known.chat_id))))
    if not gone:
        row.append(("Ignore", encode_callback("chatign", str(known.chat_id))))
    return "\n".join(lines), [row] if row else []


def _use_phrase(users: Users) -> str:
    parts = ([f"Watches {', '.join(users.watches)}"] if users.watches else []) \
        + (["the default chat"] if users.default else [])
    return " and ".join(parts)


def refuse_in_use(ctx: AdminContext, known: KnownChat, action: str) -> bool:
    """True, after saying so, when a Watch or the default chat uses the chat: it can be neither
    forgotten nor ignored (the bot would leave) until they point elsewhere."""
    users = users_of(ctx.store, known.chat_id)
    if not users:
        return False
    ctx.say(f'Can\'t {action} "{known.title}": {_use_phrase(users)} use it. Point them at '
            "another chat (or set another default chat) first.")
    ctx.answer("In use.")
    return True


def render_entry(known: KnownChat, users: Users) -> tuple[str, list[list[Button]]]:
    """One chat of the `/chats` list: what it is, whether it is usable, what uses it, and the
    buttons [Set default] (usable chats that are not the default) and [Forget]."""
    check = known.check
    gone = check.status in GONE
    lines = [f'{"Channel" if check.kind == "channel" else "Group"} "{check.title}" '
             f"(id {known.chat_id})"]
    if gone:
        lines.append("Rights: the bot is no longer in this chat.")
    elif check.ok:
        lines.append("Rights: ready, the bot can post here.")
    else:
        lines.append("Rights: Not usable yet. To fix:")
        lines += [f"- {p}" for p in check.problems]
    if check.linked_id is not None:
        name = f'"{check.linked_title}" ' if check.linked_title else ""
        lines.append(f"Discussion group: {name}(id {check.linked_id}), bot there: "
                     f"{check.linked_status or 'unknown'}")
    elif check.kind == "channel":
        lines.append("Discussion group: none linked")
    if users.watches:
        lines.append(f"Used by: {', '.join(users.watches)}")
    if users.default:
        lines.append("This is the default chat.")
    row: list[Button] = []
    if known.usable and not users.default:
        row.append(("Set default", encode_callback("chatset", str(known.chat_id))))
    row.append(("Forget", encode_callback("chatforget", str(known.chat_id))))
    return "\n".join(lines), [row]


def _warning(known: KnownChat, users: Users, changed: ChatCheck | None = None) -> str:
    """The warning for a chat in use that became unusable. `changed`: the discussion group
    whose change made the channel `known` unusable."""
    check = known.check
    if changed is None:
        gone, where = check.status in GONE, check.title
    else:
        gone = changed.status in GONE
        where = f"{changed.title} (the discussion group of {check.title})"
    subjects: list[str] = []
    if users.watches:
        subjects.append(f"Watch{'es' if len(users.watches) > 1 else ''} {', '.join(users.watches)}")
    if users.default:
        subjects.append("the default chat")
    head = "Removed from" if gone else "Lost rights in"
    text = f"{head} {where}: {' and '.join(subjects)} can't post."
    if check.problems:
        text += "\nTo fix:\n" + "\n".join(f"- {p}" for p in check.problems)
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

    def report_pasted(self, store: WatchStore, admin: int, target: int | str) -> None:
        """The `@username` or forwarded channel post an admin pasted: resolve it with getChat
        and show the report of 04 (checked now, the existing report edited in place). A chat
        that cannot be resolved or is not a channel or group is answered with why."""
        name = target if isinstance(target, str) else "that chat"
        try:
            if self._lookup is None:
                raise TelegramError("resolving chats is not available")
            chat = self._lookup(target)
        except TelegramError as exc:
            detail = getattr(exc, "description", "") or str(exc)
            self._tell(admin, f"I can't find {name}: {detail}. Check the spelling. A private "
                       "channel has no @username: forward one of its posts here instead.")
            return
        chat_id, kind = chat.get("id"), chat.get("type")
        if kind not in REPORTED_KINDS or not isinstance(chat_id, int):
            self._tell(admin, f"{name} is not a channel or group (it is a {kind}): only "
                       "channels and groups can be posting targets.")
            return
        if chat_id == admin:
            self._tell(admin, "That is this chat, the Admin chat. Name a channel or group.")
            return
        title = str(chat.get("title") or chat.get("username") or chat_id)
        result = self._check(chat_id, str(kind), title)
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
            return  # the Admin chat is not a target; claiming it is its own business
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
            if known.check.status not in GONE:
                store.save_known_chat(
                    known.chat_id, self._check(known.chat_id, known.check.kind, known.title))
                known = store.known_chat(known.chat_id) or known
            self._publish(store, admin, known)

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
        if users and not result.ok and (previous is None or previous.usable):
            shown = known or KnownChat(chat_id, result)
            self._warn(admin, _warning(shown, users, changed))

    def _publish(
        self, store: WatchStore, admin: int, known: KnownChat, *, gone: bool | None = None
    ) -> None:
        """Send the report, or edit it in place when it is already in the Admin chat.
        `gone`: the bot left the chat (default: the stored status says so)."""
        default = numeric_chat_id(store.chat_settings().get("default_chat_id"))
        text, rows = render(known, is_default=default == known.chat_id,
                            gone=known.check.status in GONE if gone is None else gone)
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
    target = message_id
    if target is None and known.report_chat_id == admin:
        target = known.report_message_id
    try:
        if target is not None and hub.edit_message_text(admin, target, text, reply_markup=markup):
            if (known.report_chat_id, known.report_message_id) != (admin, target):
                store.set_report_message(known.chat_id, admin, target)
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
    old = numeric_chat_id(ctx.store.chat_settings().get("default_chat_id"))
    ctx.store.set_chat_setting("default_chat_id", known.chat_id)
    ctx.store.set_remembered(known.chat_id)
    ctx.control.chats_changed()
    refreshed = ctx.store.known_chat(known.chat_id)
    assert refreshed is not None
    show(refreshed)
    previous = ctx.store.known_chat(old) if old is not None and old != known.chat_id else None
    if previous is not None and previous.report_chat_id == ctx.chat_id:
        text, rows = render(previous, is_default=False, gone=previous.check.status in GONE)
        send_or_edit(ctx.hub, ctx.store, ctx.chat_id, previous, text, rows)


def show_entry(ctx: AdminContext, known: KnownChat, message_id: int | None) -> None:
    text, rows = render_entry(known, users_of(ctx.store, known.chat_id))
    if message_id is None or not ctx.hub.edit_message_text(
            ctx.chat_id, message_id, text, reply_markup=keyboard(rows)):
        ctx.say(text, buttons=rows)


def list_chats(ctx: AdminContext) -> None:
    """`/chats`: one message per Known chat, each with its own buttons."""
    chats = ctx.store.known_chats()
    if not chats:
        ctx.say("No known chats yet. /addchat explains how to add the bot to a channel or group.")
        return
    for known in chats:
        text, rows = render_entry(known, users_of(ctx.store, known.chat_id))
        ctx.say(text, buttons=rows)


def register_callbacks(d: Dispatcher) -> None:
    """The buttons of a chat report: chatdef, chatmem, chatign (asks), chatleave, chatno."""

    def show(ctx: AdminContext, known: KnownChat, message_id: int | None = None) -> None:
        default = numeric_chat_id(ctx.store.chat_settings().get("default_chat_id"))
        text, rows = render(known, is_default=default == known.chat_id,
                            gone=known.check.status in GONE)
        send_or_edit(ctx.hub, ctx.store, ctx.chat_id, known, text, rows, message_id)

    def find(ctx: AdminContext, args: Sequence[str]) -> KnownChat | None:
        known = ctx.store.known_chat(int(args[0])) if args and re.fullmatch(r"-?\d+", args[0]) \
            else None
        if known is None:
            ctx.say("I don't know that chat any more. Add the bot to it again to get a new report.")
        return known

    @d.callback("chatdef")
    def _default(ctx: AdminContext, args: Sequence[str]) -> None:
        known = find(ctx, args)
        if known is None:
            return
        if not known.usable:
            ctx.answer("Not usable yet: fix what the report lists first.")
            return
        apply_default(ctx, known, lambda fresh: show(ctx, fresh, ctx.message_id))
        ctx.answer("Default chat set.")

    @d.callback("chatset")
    def _set_from_list(ctx: AdminContext, args: Sequence[str]) -> None:
        known = find(ctx, args)
        if known is None:
            return
        if not known.usable:
            ctx.answer("Not usable yet: fix what the report lists first.")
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
        if not known.usable:
            ctx.answer("Not usable yet: fix what the report lists first.")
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
