"""The Admin chat commands. Each is registered on the `Dispatcher`; see `adminchat.py`."""

from __future__ import annotations

import html
import re
import secrets
import sqlite3
import shlex
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import yaml
from tgpost import TelegramError
from watchconfig import ConfigError

from .adminchat import (
    AdminContext,
    Dispatcher,
    encode_callback,
    find_watch,
    watch_token,
    watch_yaml,
)
from .chatreport import (
    apply_hearted, chat_label, find_known, hearted_set_text, hearted_target, list_chats,
    resolve_username,
)
from .chatreport import register_callbacks as register_chat_callbacks
from .menu import ADD, HEARTED, SETTINGS, WATCHES
from .menu import register as register_menu
from .importplan import ImportPlan, parse_import, plan_import
from .source import Change, Forget, Rename, Reseed
from .sources import SOURCES, source_title
from .state import followed_count
from .watchops import post_current, rename_watch, save_settings, save_watch, set_paused, source_settings
from .watchstore import SourceImport

EXPORT_FILENAME = "watcher-config.yaml"


def build_dispatcher(clock: Callable[[], float] = time.monotonic) -> Dispatcher:
    d = Dispatcher(clock)

    d.command_order = ["menu", "list", "add", "edit", "chats", "addchat", "settings", "hearted",
                       "import",
                       "export", "cancel", "help"]

    @d.command("help", "this list")
    def _help(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        ctx.say("\n".join(d.help_lines()))

    menu = register_menu(d)  # /menu and /start (what Telegram sends when a chat is opened)

    @d.command("cancel", "cancel what is waiting for your answer")
    def _cancel(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        count = ctx.cancel_prompts()
        ctx.say("Cancelled." if count else "Nothing is waiting for an answer.")

    @d.command("addchat", "how to add the bot to a channel or group")
    def _addchat(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        bot = ctx.hub.bot_username()
        rights = "post_messages+edit_messages+delete_messages"
        ctx.say(
            "To post into a channel or group:\n\n"
            "1. Add the bot to the channel as an administrator (Post messages is required; "
            "Edit messages and Delete messages let it update and remove its Posts):\n"
            f"https://t.me/{bot}?startchannel&admin={rights}\n\n"
            "2. If the channel has a linked discussion group, add the bot there too (as "
            "an administrator, so it sees the forwarded posts):\n"
            f"https://t.me/{bot}?startgroup\n\n"
            "A report of what the bot can do there follows here automatically, with buttons "
            "to use the chat as the default chat.\n\n"
            "If no report comes, or to look at a chat again: send its @username here, or "
            "forward one of its posts (for a private channel). The bot then checks it and "
            "sends the same report.")

    @d.command("chats", "the Known chats: what uses them, set the default chat, forget a chat")
    def _chats(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        list_chats(ctx)

    @d.command("list", "the Watches of every Source, a button each: opens their card")
    def _list(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        menu.open(ctx, WATCHES, "0")

    @d.callback("edityaml")
    def _edit_as_yaml(ctx: AdminContext, args: Sequence[str]) -> None:
        found = _button_watch(ctx, args)
        if found is not None:
            _show_yaml(ctx, *found)

    @d.callback("chgchat")
    def _change_chat(ctx: AdminContext, args: Sequence[str]) -> None:
        found = _button_watch(ctx, args)
        if found is None:
            return
        source, watch = found
        token = args[1]
        rows = [[(known.title, encode_callback("setchat", source, token, str(known.chat_id)))]
                for known in ctx.store.known_chats() if known.usable]
        rows.append([("default", encode_callback("setchat", source, token, "default"))])
        now = (f"It posts to {chat_label(ctx.store, watch['chat_id'])}."
               if watch.get("chat_id") is not None else "It follows the default chat.")
        ctx.say(f"Where should '{watch['name']}' post? {now} \"default\" removes its chat_id.",
                buttons=rows)

    @d.callback("setchat")
    def _set_chat(ctx: AdminContext, args: Sequence[str]) -> None:
        found = _button_watch(ctx, args[:2])
        if found is None:
            return
        source, old = found
        name = old["name"]
        choice = args[2]
        new = {k: v for k, v in old.items() if k != "chat_id"}
        if choice == "default":
            where = "the default chat"
        else:
            known = ctx.store.known_chat(int(choice)) if re.fullmatch(r"-?\d+", choice) else None
            if known is None or not known.usable:
                ctx.say("That chat is not available (unknown or not usable): press Change chat "
                        "again to see the chats you can choose.")
                return
            new["chat_id"] = known.chat_id
            where = f'"{known.title}"'
        if new == dict(old):
            ctx.say(f"Nothing changed: '{name}' already posts to {where}.")
            return
        lines = _check(ctx, source, new, "Not changed") if "chat_id" in new else []
        if lines is None:
            return
        ctx.store.upsert_watch(source, new)
        ctx.control.changed(source)  # chat_id is no fetch key: no Reseed, nothing posted again
        paused = (" It is paused: Resume it in /list for this to take effect."
                  if name in ctx.store.paused_names(source) else "")
        ctx.say(f"'{name}' now posts to {where}. {_when(ctx, source)}{paused}\n"
                f"Items already seen are not posted again.{_result(lines)}")

    @d.callback("pause")
    def _pause(ctx: AdminContext, args: Sequence[str]) -> None:
        _set_paused(ctx, args, True)

    @d.callback("resume")
    def _resume(ctx: AdminContext, args: Sequence[str]) -> None:
        _set_paused(ctx, args, False)

    @d.callback("remove")
    def _remove(ctx: AdminContext, args: Sequence[str]) -> None:
        found = _button_watch(ctx, args)
        if found is None:
            return
        source, watch = found
        token = args[1]
        kept = followed_count(ctx.store.path, source, watch["name"])
        stay = (f" {kept} Hearted item{'s' if kept != 1 else ''} stay{'' if kept != 1 else 's'} "
                "followed (their records and Message map are kept): they are still re-checked and "
                "their Posts edited, but never deleted for no longer matching." if kept else "")
        ctx.say(f"Remove {source_title(source)} Watch '{watch['name']}'? Its seen "
                "items, Message map and hearts are deleted, so a Watch with this name starts "
                f"again like a first run. Its Posts stay in their chats.{stay} "
                "This cannot be undone.",
                buttons=[[("Confirm", encode_callback("rmyes", source, token)),
                          ("Cancel", encode_callback("rmno", source, token))]])

    @d.callback("rmno")
    def _remove_cancel(ctx: AdminContext, args: Sequence[str]) -> None:
        ctx.answer()
        ctx.say("Cancelled; nothing was changed.")

    @d.callback("rmyes")
    def _remove_confirmed(ctx: AdminContext, args: Sequence[str]) -> None:
        found = _button_watch(ctx, args)
        if found is None:
            return
        source, watch = found
        name = watch["name"]
        running = ctx.control.is_running(source)
        ctx.control.changed(source, Forget(name))  # removes it and its state, between cycles
        if not running and find_watch(ctx.store.all_sections(), source, args[1]) is not None:
            return  # it did not work; the Admin chat was told why
        ctx.say(f"'{name}' is removed as soon as the current cycle of "
                f"{source_title(source)} has ended; you get a message then."
                if running else f"Removed '{name}' and its state. Its Posts stay in their chats.")

    @d.callback("source")
    def _source_switch(ctx: AdminContext, args: Sequence[str]) -> None:
        source, state = args
        if source not in SOURCES or state not in ("on", "off"):
            ctx.say("This button is no longer valid.")
            return
        on = state == "on"
        ctx.store.set_enabled(source, on)
        ctx.control.changed(source)
        ctx.answer()
        title = source_title(source)
        if not on:
            ctx.say(f"{title} is switched off. It stops after its current cycle; its Watches "
                    "and state are kept.")
        elif not ctx.store.watches(source):
            ctx.say(f"{title} is switched on, but has no Watches yet. It starts with the first one.")
        else:
            ctx.say(f"{title} is switched on. It starts now.")

    @d.command("settings", "show or change a Source's settings: /settings <source> [YAML]")
    def _settings(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        source, block = (args.split(None, 1) + [""])[:2] if args else ("", "")
        if not args:
            menu.open(ctx, SETTINGS)
            return
        if source not in SOURCES:
            ctx.say(f"Usage: /settings <source> with <source> one of {', '.join(SOURCES)}. "
                    "Add the new settings as a YAML block to change them.")
            return
        title = source_title(source)
        watch_key = SOURCES[source].watch_key
        current = source_settings(ctx, source)
        if not block.strip():
            shown = yaml.safe_dump(current, sort_keys=False) if current else "{}\n"
            ctx.say(f"{title} settings (keys left out use their defaults):\n"
                    f"<pre>{html.escape(shown)}</pre>\nTo change them, send /settings {source} "
                    "followed by the complete new YAML.", html_text=True)
            return
        try:
            new = yaml.safe_load(block)
        except yaml.YAMLError as exc:
            ctx.say(f"Not changed: that is not valid YAML ({exc}).")
            return
        if new is None:
            new = {}
        if not isinstance(new, dict):
            ctx.say("Not changed: the settings must be YAML key: value lines.")
            return
        if watch_key in new:
            ctx.say(f"Not changed: '{watch_key}' are not settings; change Watches with "
                    "/add, /edit and /remove.")
            return
        try:
            ctx.say(save_settings(ctx, source, new))
        except ConfigError as exc:
            ctx.say(f"Not changed: {exc}")

    @d.command("hearted", "the Hearted chat: /hearted, /hearted <chat id or title>, /hearted off")
    def _hearted(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        ref = args.strip()
        if not ref:
            menu.open(ctx, HEARTED)
            return
        if ref.casefold() in ("off", "unset", "none"):
            if ctx.store.hearted_chat() is None:
                ctx.say("No Hearted chat is set.")
                return
            ctx.say(f"Hearted chat unset. {apply_hearted(ctx, None)}")
            return
        known = find_known(ctx.store, ref)
        if known is None:
            ctx.say(f"Not changed: I don't know a chat '{ref}'. /chats lists the Known chats; "
                    "name one by its id or exact title.")
            return
        target, reason = hearted_target(ctx, known)
        if reason is not None:
            ctx.say(f'Not changed: "{known.title}" can\'t be the Hearted chat: {reason}')
            return
        ctx.say(f"{hearted_set_text(known, target)} {apply_hearted(ctx, target)}")

    @d.command("export", "send every Source's settings and Watches as one YAML file (a backup)")
    def _export(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        enabled = ctx.store.enabled_sections()
        # a Source without Watches is no valid config section (and nothing worth backing up)
        sections = {src: s for src, s in ctx.store.export_sections().items() if s[SOURCES[src].watch_key]}
        if not sections:
            ctx.say("Nothing to export: no Watches yet.")
            return
        off = [source_title(s) for s in sections if s not in enabled]
        caption = ("Every Source in the layout of the old config file; a paused Watch carries "
                   "`paused: true`.")
        if off:
            caption += f" Switched off: {', '.join(off)} (importing does not switch it on)."
        ctx.send_file(EXPORT_FILENAME, export_document(sections).encode(), caption)

    # ---- /add and /edit ------------------------------------------------------------------------
    @d.command("add", "add a Watch with buttons, or /add <source> and a YAML block or .yaml file")
    def _add(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        words = args.split(None, 1)
        if not words and "document" not in message:
            menu.open(ctx, ADD)  # buttons: Source, name, required fields
            return
        source, block = (words[0], words[1] if len(words) > 1 else "") if words else ("", "")
        if source not in SOURCES:
            ctx.say(f"Usage: /add <source> with <source> one of {', '.join(SOURCES)}, then "
                    "the Watch as YAML (one entry of the config's list) in the same message, "
                    "or as an attached .yaml file with /add <source> as its caption.")
            return
        watch = _read_watch(ctx, block, message, "Not added")
        if watch is None or not resolve_username(ctx, watch, "Not added"):
            return
        name = watch["name"]
        if any(w["name"] == name for w in _watches(ctx, source)):
            ctx.say(f"Not added: there is already a Watch '{name}' in "
                    f"{source_title(source)}. Use /edit {name} to change it.")
            return
        lines = _check(ctx, source, watch, "Not added")
        if lines is None:
            return
        ctx.store.upsert_watch(source, watch)
        ctx.control.changed(source)
        ctx.say(f"Added '{name}'. {_when(ctx, source)}\nIt starts like a first run: "
                + ("it posts the current matches (backfill)." if watch.get("backfill")
                   else "the current items are only recorded, nothing is posted for them.")
                + _result(lines),
                buttons=[] if watch.get("backfill") else [_post_button(source, name)])

    @d.command("edit", "change a Watch: /edit <name> opens it; with YAML underneath it saves")
    def _edit(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        head, _, block = args.partition("\n")
        if not head.strip() and not block.strip() and "document" not in message:
            menu.open(ctx, WATCHES, "0")
            return
        found = _find_by_name(ctx, head.strip())
        if isinstance(found, str):
            ctx.say(found)
            return
        source, old = found
        name = old["name"]
        if not block.strip() and "document" not in message:
            menu.open_card(ctx, source, name)
            return
        new = _read_watch(ctx, block, message, "Not changed")
        if new is None or not resolve_username(ctx, new, "Not changed"):
            return
        if new["name"] != name:
            ctx.say(f"Not changed: the name cannot be changed here (it is '{name}', the YAML "
                    f"says '{new['name']}'). /rename moves a Watch to a new name.")
            return
        if new == old:
            ctx.say("Nothing changed: that is the Watch as it is.")
            return
        try:
            saved = save_watch(ctx, source, old, new)
        except ConfigError as exc:
            ctx.say(f"Not changed: {exc}")
            return
        fetch, lines = saved.reseeded, saved.checked
        what = (f"{', '.join(fetch)} changed, so '{name}' is seeded again silently, like a first "
                "run: what is online now is recorded without a Post." if fetch else
                "Items already seen are not judged again; the new rules apply to new items.")
        paused = (" It is paused: Resume it in /list for this to take effect."
                  if name in ctx.store.paused_names(source) else "")
        ctx.say(f"Changed '{name}'. {_when(ctx, source)}{paused}\n{what}{_result(lines)}",
                buttons=[_post_button(source, name)])

    @d.command("rename", "rename a Watch, keeping its state: /rename <old> <new> (quote names with spaces)")
    def _rename(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        try:
            words = shlex.split(args)
        except ValueError as exc:
            ctx.say(f"Not renamed: {exc}. Put names with spaces in double quotes.")
            return
        only = words.pop(0) if len(words) == 3 and words[0] in SOURCES else None
        if len(words) != 2:
            ctx.say("Usage: /rename <old> <new>, with names that contain spaces in double quotes "
                    "(/rename <source> <old> <new> if the name exists in several Sources).")
            return
        old_name, new_name = words
        hits = [(src, w) for src in SOURCES if only in (None, src)
                for w in _watches(ctx, src) if w["name"] == old_name]
        if len(hits) > 1:
            ctx.say(f"Not renamed: '{old_name}' exists in several Sources; say which: /rename "
                    f"<source> {shlex.quote(old_name)} {shlex.quote(new_name)} with <source> one "
                    f"of {', '.join(SOURCES)}.")
            return
        if not hits:
            ctx.say(f"Not renamed: there is no Watch '{old_name}'. /list shows the Watches.")
            return
        source, old = hits[0]
        result = rename_watch(ctx, source, old, new_name)
        if result.text:
            ctx.say(result.text)

    @d.callback("postnow")
    def _post_now(ctx: AdminContext, args: Sequence[str]) -> None:
        found = _button_watch(ctx, args)
        if found is None:
            return
        if reply := post_current(ctx, *found):  # else the status message is the reply
            ctx.say(reply)

    # ---- /import -------------------------------------------------------------------------------
    pending: list[_PendingImport] = []  # at most one: a new /import replaces the last one

    @d.command("import", "import Watches from YAML: /import merges; /import replace also removes the Watches the file lacks, in the Sources it contains")
    def _import(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        words = args.split(None, 1)
        replace = bool(words) and words[0] == "replace"
        block = (words[1] if len(words) > 1 else "") if replace else args
        text = _read_text(ctx, block, message, "Not imported", "the Source sections")
        if text is None:
            return
        file = parse_import(ctx, text)
        if file is None or not _resolve_import(ctx, file):
            return
        plan = plan_import(ctx, file, replace)
        if plan is None:
            return
        if not _validate_import(ctx, plan):
            return
        pending.clear()
        if not plan.changes():
            ctx.say("Nothing to import: " + "; ".join(plan.summary()) + ". Nothing changes.")
            return
        token = secrets.token_hex(4)
        pending.append(_PendingImport(token, replace, file, plan, time.monotonic()))
        ctx.say(("Import (replace)" if replace else "Import (merge)")
                + " checked, nothing is changed yet:\n" + "\n".join(plan.summary_lines())
                + "\nConfirm to apply it.",
                buttons=[[("Confirm", encode_callback("impyes", token)),
                          ("Cancel", encode_callback("impno", token))]])

    @d.callback("impno")
    def _import_cancel(ctx: AdminContext, args: Sequence[str]) -> None:
        ctx.answer()
        if _take(pending, args[0]) is None:
            ctx.say("This import has expired or was already handled; nothing was changed.")
        else:
            ctx.say("Cancelled; nothing was changed.")

    @d.callback("impyes")
    def _import_confirm(ctx: AdminContext, args: Sequence[str]) -> None:
        ctx.answer()
        job = _take(pending, args[0])
        if job is None or time.monotonic() - job.created > PENDING_IMPORT_SECONDS:
            ctx.say("This import has expired or was already handled; nothing was changed. "
                    "Send /import again.")
            return
        plan = plan_import(ctx, job.file, job.replace)
        if plan is None or plan != job.plan:  # the stored Watches changed since the check
            if plan is not None:
                ctx.say("The Watches changed since the import was checked; nothing was changed. "
                        "Send /import again.")
            return
        try:  # settings, Watches and paused flags of every Source: one transaction
            ctx.store.apply_import([
                SourceImport(src, sp.settings, [*sp.add, *sp.change], sp.paused)
                for src, sp in plan.sources.items()])
        except sqlite3.Error as exc:
            ctx.say(f"The import did not work ({exc}); nothing was changed.")
            return
        for source, sp in plan.sources.items():  # saved: now the Sources hear of it
            changes: list[Change] = [Reseed(w["name"]) for w in sp.reseed]
            changes += [Forget(name) for name in sp.remove]
            ctx.control.changed(source, *changes)
        notes = [f"{source_title(src)} is switched off; the changes are saved and apply "
                 "when you switch it on in /list." for src, sp in plan.sources.items()
                 if sp.changes() and not ctx.store.is_enabled(src)]
        ctx.say("Imported: " + "; ".join(plan.summary()) + "." + "".join(f"\n{n}" for n in notes)
                + ("\nRemovals of a running Source happen between its cycles."
                   if any(sp.remove and ctx.control.is_running(src)
                          for src, sp in plan.sources.items()) else ""))

    register_chat_callbacks(d)
    return d


PENDING_IMPORT_SECONDS = 900.0


@dataclass
class _PendingImport:
    token: str
    replace: bool
    file: dict[str, dict[str, Any]]  # what was checked: source -> section
    plan: ImportPlan  # what it would do; the same plan again is needed to apply it
    created: float


def _take(pending: list[_PendingImport], token: str) -> _PendingImport | None:
    """The pending import if `token` is its token; it can be taken once."""
    if pending and pending[0].token == token:
        return pending.pop()
    return None


def _resolve_import(ctx: AdminContext, file: Mapping[str, Mapping[str, Any]]) -> bool:
    """Turn every `chat_id: "@username"` of the file into the numeric id. False after telling
    the user which Watch could not be resolved: nothing is planned or saved then."""
    for source, section in file.items():
        for watch in section[SOURCES[source].watch_key]:
            if not resolve_username(
                    ctx, watch, f"Not imported: {source_title(source)} '{watch['name']}'"):
                return False
    return True


def _validate_import(ctx: AdminContext, plan: ImportPlan) -> bool:
    """The parser over every resulting section and the network checks of every added or
    changed Watch, as /add and /edit do. Says what is wrong and returns False on the first
    problem: nothing is saved before all of it passed."""
    for source, sp in plan.sources.items():
        try:
            ctx.control.check_section(source, sp.result)
        except ConfigError as exc:
            ctx.say(f"Not imported: {sp.title}: {exc} Nothing was changed.")
            return False
    for source, sp in plan.sources.items():
        for watch in [*sp.add, *sp.change]:
            if _check(ctx, source, watch, f"Not imported: {sp.title} '{watch['name']}'") is None:
                return False
    return True


def _set_paused(ctx: AdminContext, args: Sequence[str], paused: bool) -> None:
    found = _button_watch(ctx, args)
    if found is not None:
        ctx.say(set_paused(ctx, found[0], found[1]["name"], paused))


def _button_watch(
    ctx: AdminContext, args: Sequence[str]
) -> tuple[str, Mapping[str, Any]] | None:
    """The Watch a button of a Watch message (`source`, name token) stands for. Answers the
    press; None, after telling the user, when the Watch is gone."""
    source, token = args
    watch = find_watch(ctx.store.all_sections(), source, token)
    ctx.answer()
    if watch is None:
        ctx.say("That Watch no longer exists.")
        return None
    return source, watch


def _post_button(source: str, name: str) -> list[tuple[str, str]]:
    return [("Post current matches", encode_callback("postnow", source, watch_token(name)))]


def _watches(ctx: AdminContext, source: str) -> list[dict[str, Any]]:
    return ctx.store.watches(source)


def _find_by_name(ctx: AdminContext, text: str) -> tuple[str, Mapping[str, Any]] | str:
    """The Watch `text` names (`name` or `source name`), or what to tell the user."""
    if not text:
        return "Usage: /edit <name>. /list shows the Watches."
    words = text.split(None, 1)
    wanted = [(None, text)] + ([(words[0], words[1])] if words[0] in SOURCES and len(words) > 1
                               else [])
    for only, name in wanted:
        hits = [(src, w) for src in SOURCES if only in (None, src)
                for w in _watches(ctx, src) if w["name"] == name]
        if len(hits) > 1:
            return (f"'{name}' exists in several Sources; say which: /edit <source> {name} "
                    f"with <source> one of {', '.join(SOURCES)}.")
        if hits:
            return hits[0]
    return f"There is no Watch '{text}'. /list shows the Watches."


def _show_yaml(ctx: AdminContext, source: str, watch: Mapping[str, Any]) -> None:
    name = watch["name"]
    ctx.say(f"{source_title(source)} Watch '{name}', as it is now:\n"
            f"<pre>{html.escape(watch_yaml(watch))}</pre>\nTo change it, send /edit {name} with "
            "the complete new YAML underneath (or attached as a .yaml file). The name cannot be "
            "changed here; /rename does that.", html_text=True)


def _read_text(
    ctx: AdminContext, block: str, message: Mapping[str, Any], refusal: str, what: str
) -> str | None:
    """The YAML text of the message (underneath the command or an attached file), or None
    after telling the user why not."""
    text = block
    document = message.get("document")
    if not text.strip() and document:
        name = str(document.get("file_name", ""))
        if not name.lower().endswith((".yaml", ".yml")):
            ctx.say(f"{refusal}: the attached file '{name}' is not a .yaml file.")
            return None
        try:
            text = ctx.hub.download_file(str(document["file_id"])).decode()
        except (TelegramError, UnicodeDecodeError, KeyError) as exc:
            ctx.say(f"{refusal}: could not read the attached file ({exc}).")
            return None
    if not text.strip():
        ctx.say(f"{refusal}: no YAML. Send {what} as a YAML block under the command, or "
                "as an attached .yaml file.")
        return None
    return text


def _read_watch(
    ctx: AdminContext, block: str, message: Mapping[str, Any], refusal: str
) -> dict[str, Any] | None:
    """The Watch the message carries (YAML underneath or an attached file), or None after
    telling the user why not. A one-element list is accepted, as in the config file."""
    text = _read_text(ctx, block, message, refusal, "the Watch")
    if text is None:
        return None
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        ctx.say(f"{refusal}: that is not valid YAML ({exc}).")
        return None
    if isinstance(loaded, list) and len(loaded) == 1:
        loaded = loaded[0]
    if not isinstance(loaded, dict):
        ctx.say(f"{refusal}: expected one Watch as key: value lines, like one entry of the "
                "config's list.")
        return None
    if not isinstance(loaded.get("name"), str) or not loaded["name"].strip():
        ctx.say(f"{refusal}: the Watch needs a 'name'.")
        return None
    return loaded


def _check(
    ctx: AdminContext, source: str, watch: Mapping[str, Any], refusal: str
) -> list[str] | None:
    """The parser and the network checks; None after telling the user what failed."""
    try:
        return ctx.control.check_watch(source, {SOURCES[source].watch_key: [dict(watch)]}, watch["name"])
    except ConfigError as exc:
        ctx.say(f"{refusal}: {exc}")
        return None


def _when(ctx: AdminContext, source: str) -> str:
    title = source_title(source)
    if not ctx.store.is_enabled(source):
        return f"{title} is switched off; switch it on in /list for this to take effect."
    return ("It applies at the next cycle." if ctx.control.is_running(source)
            else f"{title} starts now.")


def _result(lines: Sequence[str]) -> str:
    return "\nChecked: " + "; ".join(lines) + "." if lines else ""


def export_document(sections: Mapping[str, Mapping[str, Any]]) -> str:
    """The Source sections as YAML in the layout of the old config; parses back unchanged."""
    return yaml.safe_dump(dict(sections), sort_keys=False, allow_unicode=True)
