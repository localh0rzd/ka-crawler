"""The Admin chat commands. Each is registered on the `Dispatcher`; see `adminchat.py`."""

from __future__ import annotations

import html
import shlex
from collections.abc import Mapping, Sequence
from typing import Any

import yaml
from tgpost import TelegramError
from watchconfig import ConfigError

from .adminchat import (
    SOURCE_TITLES,
    AdminContext,
    Dispatcher,
    encode_callback,
    find_watch,
    watch_token,
    watch_yaml,
)
from .source import Forget, PostCurrent, Rename, Reseed
from .watchstore import FETCH_KEYS, WATCH_KEYS

EXPORT_FILENAME = "watcher-config.yaml"


def build_dispatcher() -> Dispatcher:
    d = Dispatcher()

    @d.command("help", "this list")
    def _help(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        ctx.say("\n".join(d.help_lines()))

    d.command("start", "")(_help)  # what Telegram sends when a chat with the bot is opened

    @d.command("list", "the Watches of every Source, with a button to show each")
    def _list(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        sections = ctx.store.all_sections()
        enabled = ctx.store.enabled_sections()
        shown = False
        for source, section in sections.items():
            names = [w["name"] for w in section[WATCH_KEYS[source]]]
            paused = ctx.store.paused_names(source)
            title = SOURCE_TITLES.get(source, source)
            on = source in enabled
            switch = ("Switch off", "off") if on else ("Switch on", "on")
            rows = [[(f"{name} (paused)" if name in paused else name,
                      encode_callback("show", source, watch_token(name)))] for name in names]
            rows.append([(switch[0], encode_callback("source", source, switch[1]))])
            summary = (f"{len(names)} Watch{'es' if len(names) != 1 else ''}"
                       f"{f', {len(paused)} paused' if paused else ''}"
                       if names else "no Watches")
            ctx.say(f"{title}{'' if on else ' (off)'}: {summary}", buttons=rows)
            shown = True
        if not shown:
            ctx.say("No Watches yet.")

    @d.callback("show")
    def _show(ctx: AdminContext, args: Sequence[str]) -> None:
        source, token = args
        watch = find_watch(ctx.store.all_sections(), source, token)
        ctx.answer()
        if watch is None:
            ctx.say("That Watch no longer exists.")
            return
        paused = watch["name"] in ctx.store.paused_names(source)
        toggle = (("Resume", "resume") if paused else ("Pause", "pause"))
        ctx.say(f"{'Paused. ' if paused else ''}<pre>{html.escape(watch_yaml(watch))}</pre>",
                html_text=True,
                buttons=[[(toggle[0], encode_callback(toggle[1], source, token)),
                          ("Remove", encode_callback("remove", source, token))]])

    @d.callback("pause")
    def _pause(ctx: AdminContext, args: Sequence[str]) -> None:
        _set_paused(ctx, args, True)

    @d.callback("resume")
    def _resume(ctx: AdminContext, args: Sequence[str]) -> None:
        _set_paused(ctx, args, False)

    @d.callback("remove")
    def _remove(ctx: AdminContext, args: Sequence[str]) -> None:
        source, token = args
        watch = find_watch(ctx.store.all_sections(), source, token)
        ctx.answer()
        if watch is None:
            ctx.say("That Watch no longer exists.")
            return
        ctx.say(f"Remove {SOURCE_TITLES.get(source, source)} Watch '{watch['name']}'? Its seen "
                "items, Message map and hearts are deleted, so a Watch with this name starts "
                "again like a first run. Its Posts stay in their chats. This cannot be undone.",
                buttons=[[("Confirm", encode_callback("rmyes", source, token)),
                          ("Cancel", encode_callback("rmno", source, token))]])

    @d.callback("rmno")
    def _remove_cancel(ctx: AdminContext, args: Sequence[str]) -> None:
        ctx.answer()
        ctx.say("Cancelled; nothing was changed.")

    @d.callback("rmyes")
    def _remove_confirmed(ctx: AdminContext, args: Sequence[str]) -> None:
        source, token = args
        watch = find_watch(ctx.store.all_sections(), source, token)
        ctx.answer()
        if watch is None:
            ctx.say("That Watch no longer exists.")
            return
        name = watch["name"]
        running = ctx.control.is_running(source)
        ctx.control.changed(source, Forget(name))  # removes it and its state, between cycles
        if not running and find_watch(ctx.store.all_sections(), source, token) is not None:
            return  # it did not work; the Admin chat was told why
        ctx.say(f"'{name}' is removed as soon as the current cycle of "
                f"{SOURCE_TITLES.get(source, source)} has ended; you get a message then."
                if running else f"Removed '{name}' and its state. Its Posts stay in their chats.")

    @d.callback("source")
    def _source_switch(ctx: AdminContext, args: Sequence[str]) -> None:
        source, state = args
        if source not in WATCH_KEYS or state not in ("on", "off"):
            ctx.say("This button is no longer valid.")
            return
        on = state == "on"
        ctx.store.set_enabled(source, on)
        ctx.control.changed(source)
        ctx.answer()
        title = SOURCE_TITLES.get(source, source)
        if not on:
            ctx.say(f"{title} is switched off. It stops after its current cycle; its Watches "
                    "and state are kept.")
        elif not ctx.store.all_sections()[source][WATCH_KEYS[source]]:
            ctx.say(f"{title} is switched on, but has no Watches yet. It starts with the first one.")
        else:
            ctx.say(f"{title} is switched on. It starts now.")

    @d.command("settings", "show or change a Source's settings: /settings <source> [YAML]")
    def _settings(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        source, block = (args.split(None, 1) + [""])[:2] if args else ("", "")
        if source not in WATCH_KEYS:
            ctx.say(f"Usage: /settings <source> with <source> one of {', '.join(WATCH_KEYS)}. "
                    "Add the new settings as a YAML block to change them.")
            return
        title = SOURCE_TITLES.get(source, source)
        watch_key = WATCH_KEYS[source]
        section = ctx.store.all_sections().get(source, {watch_key: []})
        current = {k: v for k, v in section.items() if k != watch_key}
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
            ctx.control.check_section(source, {**new, watch_key: section[watch_key]})
        except ConfigError as exc:
            ctx.say(f"Not changed: {exc}")
            return
        ctx.store.set_settings(source, new)
        ctx.control.changed(source)
        when = "at its next cycle" if ctx.control.is_running(source) else "when it starts"
        ctx.say(f"{title} settings saved; they apply {when}.")

    @d.command("export", "send every Source's settings and Watches as one YAML file (a backup)")
    def _export(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        enabled = ctx.store.enabled_sections()
        # a Source without Watches is no valid config section (and nothing worth backing up)
        sections = {src: s for src, s in ctx.store.all_sections().items() if s[WATCH_KEYS[src]]}
        if not sections:
            ctx.say("Nothing to export: no Watches yet.")
            return
        off = [SOURCE_TITLES.get(s, s) for s in sections if s not in enabled]
        caption = "Every Source in the layout of the old config file."
        if off:
            caption += f" Switched off: {', '.join(off)} (importing switches it on)."
        ctx.send_file(EXPORT_FILENAME, export_document(sections).encode(), caption)

    # ---- /add and /edit ------------------------------------------------------------------------
    @d.command("add", "add a Watch: /add <source> and a YAML block or attached .yaml file")
    def _add(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        words = args.split(None, 1)
        source, block = (words[0], words[1] if len(words) > 1 else "") if words else ("", "")
        if source not in WATCH_KEYS:
            ctx.say(f"Usage: /add <source> with <source> one of {', '.join(WATCH_KEYS)}, then "
                    "the Watch as YAML (one entry of the config's list) in the same message, "
                    "or as an attached .yaml file with /add <source> as its caption.")
            return
        watch = _read_watch(ctx, block, message, "Not added")
        if watch is None:
            return
        name = watch["name"]
        if any(w["name"] == name for w in _watches(ctx, source)):
            ctx.say(f"Not added: there is already a Watch '{name}' in "
                    f"{SOURCE_TITLES.get(source, source)}. Use /edit {name} to change it.")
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

    @d.command("edit", "change a Watch: /edit <name>, then send the changed YAML")
    def _edit(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        head, _, block = args.partition("\n")
        found = _find_by_name(ctx, head.strip())
        if isinstance(found, str):
            ctx.say(found)
            return
        source, old = found
        name = old["name"]
        title = SOURCE_TITLES.get(source, source)
        if not block.strip() and "document" not in message:
            ctx.say(f"{title} Watch '{name}', as it is now:\n<pre>{html.escape(watch_yaml(old))}"
                    f"</pre>\nTo change it, send /edit {name} with the complete new YAML "
                    "underneath (or attached as a .yaml file). The name cannot be changed; "
                    "/rename does that.", html_text=True)
            return
        new = _read_watch(ctx, block, message, "Not changed")
        if new is None:
            return
        if new["name"] != name:
            ctx.say(f"Not changed: the name cannot be changed here (it is '{name}', the YAML "
                    f"says '{new['name']}'). /rename moves a Watch to a new name.")
            return
        if new == old:
            ctx.say("Nothing changed: that is the Watch as it is.")
            return
        lines = _check(ctx, source, new, "Not changed")
        if lines is None:
            return
        fetch = [k for k in FETCH_KEYS[source] if old.get(k) != new.get(k)]
        ctx.store.upsert_watch(source, new)
        if fetch:
            ctx.control.changed(source, Reseed(name))
        else:
            ctx.control.changed(source)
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
        only = words.pop(0) if len(words) == 3 and words[0] in WATCH_KEYS else None
        if len(words) != 2:
            ctx.say("Usage: /rename <old> <new>, with names that contain spaces in double quotes "
                    "(/rename <source> <old> <new> if the name exists in several Sources).")
            return
        old_name, new_name = words
        hits = [(src, w) for src in WATCH_KEYS if only in (None, src)
                for w in _watches(ctx, src) if w["name"] == old_name]
        if len(hits) > 1:
            ctx.say(f"Not renamed: '{old_name}' exists in several Sources; say which: /rename "
                    f"<source> {shlex.quote(old_name)} {shlex.quote(new_name)} with <source> one "
                    f"of {', '.join(WATCH_KEYS)}.")
            return
        if not hits:
            ctx.say(f"Not renamed: there is no Watch '{old_name}'. /list shows the Watches.")
            return
        source, old = hits[0]
        title = SOURCE_TITLES.get(source, source)
        if new_name == old_name:
            ctx.say("Nothing changed: that is already its name.")
            return
        if any(w["name"] == new_name for w in _watches(ctx, source)):
            ctx.say(f"Not renamed: there is already a Watch '{new_name}' in {title}.")
            return
        try:  # the parser decides which names are valid
            ctx.control.check_section(source, {WATCH_KEYS[source]: [{**old, "name": new_name}]})
        except ConfigError as exc:
            ctx.say(f"Not renamed: {exc}")
            return
        ctx.control.changed(source, Rename(old_name, new_name))
        if any(w["name"] == new_name for w in _watches(ctx, source)):
            ctx.say(f"Renamed '{old_name}' to '{new_name}'. Its state, Posts and place in the "
                    "list are kept; nothing is posted again.")
        elif any(w["name"] == old_name for w in _watches(ctx, source)):
            if ctx.control.is_running(source):
                ctx.say(f"'{old_name}' is renamed to '{new_name}' after the current cycle of "
                        f"{title}, between two cycles. Its state, Posts and place in the list "
                        "are kept.")
            # otherwise the change failed and was reported already
        else:
            ctx.say("That Watch no longer exists.")

    @d.callback("postnow")
    def _post_now(ctx: AdminContext, args: Sequence[str]) -> None:
        source, token = args
        watch = find_watch(ctx.store.all_sections(), source, token)
        ctx.answer()
        if watch is None:
            ctx.say("That Watch no longer exists.")
        elif watch["name"] in ctx.store.paused_names(source):
            ctx.say(f"'{watch['name']}' is paused; resume it first.")
        elif not ctx.control.is_running(source):
            ctx.say(f"{SOURCE_TITLES.get(source, source)} is not running; switch it on in "
                    "/list and press the button again.")
        else:
            ctx.control.changed(source, PostCurrent(watch["name"]))  # pressing twice is one
            ctx.say(f"'{watch['name']}' posts the matches that are online now and have no Post "
                    "yet at its next cycle.")

    return d


def _set_paused(ctx: AdminContext, args: Sequence[str], paused: bool) -> None:
    source, token = args
    watch = find_watch(ctx.store.all_sections(), source, token)
    ctx.answer()
    if watch is None:
        ctx.say("That Watch no longer exists.")
        return
    name = watch["name"]
    if (name in ctx.store.paused_names(source)) == paused:
        ctx.say(f"'{name}' is already {'paused' if paused else 'running'}.")
        return
    ctx.store.set_paused(source, name, paused)
    ctx.control.changed(source)
    title = SOURCE_TITLES.get(source, source)
    if paused:
        ctx.say(f"Paused '{name}': it is not polled and its Hearted Posts are not re-checked "
                "(hearts on them are still recorded). Its state is kept; Resume in /list continues "
                "where it stopped.")
    elif not ctx.store.is_enabled(source):
        ctx.say(f"Resumed '{name}'. {title} is switched off; switch it on in /list.")
    else:
        ctx.say(f"Resumed '{name}'. It continues without seeding again: what appeared while it "
                "was paused is judged like any new item.")


def _post_button(source: str, name: str) -> list[tuple[str, str]]:
    return [("Post current matches", encode_callback("postnow", source, watch_token(name)))]


def _watches(ctx: AdminContext, source: str) -> list[Mapping[str, Any]]:
    return list(ctx.store.all_sections().get(source, {}).get(WATCH_KEYS[source], []))


def _find_by_name(ctx: AdminContext, text: str) -> tuple[str, Mapping[str, Any]] | str:
    """The Watch `text` names (`name` or `source name`), or what to tell the user."""
    if not text:
        return "Usage: /edit <name>. /list shows the Watches."
    words = text.split(None, 1)
    wanted = [(None, text)] + ([(words[0], words[1])] if words[0] in WATCH_KEYS and len(words) > 1
                               else [])
    for only, name in wanted:
        hits = [(src, w) for src in WATCH_KEYS if only in (None, src)
                for w in _watches(ctx, src) if w["name"] == name]
        if len(hits) > 1:
            return (f"'{name}' exists in several Sources; say which: /edit <source> {name} "
                    f"with <source> one of {', '.join(WATCH_KEYS)}.")
        if hits:
            return hits[0]
    return f"There is no Watch '{text}'. /list shows the Watches."


def _read_watch(
    ctx: AdminContext, block: str, message: Mapping[str, Any], refusal: str
) -> dict[str, Any] | None:
    """The Watch the message carries (YAML underneath or an attached file), or None after
    telling the user why not. A one-element list is accepted, as in the config file."""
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
        ctx.say(f"{refusal}: no YAML. Send the Watch as a YAML block under the command, or "
                "as an attached .yaml file.")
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
        return ctx.control.check_watch(source, {WATCH_KEYS[source]: [dict(watch)]}, watch["name"])
    except ConfigError as exc:
        ctx.say(f"{refusal}: {exc}")
        return None


def _when(ctx: AdminContext, source: str) -> str:
    title = SOURCE_TITLES.get(source, source)
    if not ctx.store.is_enabled(source):
        return f"{title} is switched off; switch it on in /list for this to take effect."
    return ("It applies at the next cycle." if ctx.control.is_running(source)
            else f"{title} starts now.")


def _result(lines: Sequence[str]) -> str:
    return "\nChecked: " + "; ".join(lines) + "." if lines else ""


def export_document(sections: Mapping[str, Mapping[str, Any]]) -> str:
    """The Source sections as YAML in the layout of the old config; parses back unchanged."""
    return yaml.safe_dump(dict(sections), sort_keys=False, allow_unicode=True)
