"""The Admin chat commands. Each is registered on the `Dispatcher`; see `adminchat.py`."""

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from typing import Any

import yaml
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
from .watchstore import WATCH_KEYS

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
            title = SOURCE_TITLES.get(source, source)
            on = source in enabled
            switch = ("Switch off", "off") if on else ("Switch on", "on")
            rows = [[(name, encode_callback("show", source, watch_token(name)))] for name in names]
            rows.append([(switch[0], encode_callback("source", source, switch[1]))])
            summary = (f"{len(names)} Watch{'es' if len(names) != 1 else ''}"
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
        ctx.say(f"<pre>{html.escape(watch_yaml(watch))}</pre>", html_text=True)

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

    return d


def export_document(sections: Mapping[str, Mapping[str, Any]]) -> str:
    """The Source sections as YAML in the layout of the old config; parses back unchanged."""
    return yaml.safe_dump(dict(sections), sort_keys=False, allow_unicode=True)
