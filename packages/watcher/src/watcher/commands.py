"""The Admin chat commands. Each is registered on the `Dispatcher`; see `adminchat.py`."""

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from typing import Any

import yaml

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
            state = "" if source in enabled else " (off)"
            if not names:
                ctx.say(f"{title}{state}: no Watches")
                shown = True
                continue
            ctx.say(
                f"{title}{state}: {len(names)} Watch{'es' if len(names) != 1 else ''}",
                buttons=[[(name, encode_callback("show", source, watch_token(name)))]
                         for name in names],
            )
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
