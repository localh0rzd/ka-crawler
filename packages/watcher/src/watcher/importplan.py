"""Planning an Admin chat import: reading the document, and working out what it would add,
change, remove and re-seed against the stored Watches. Nothing here writes or talks to Telegram
beyond answering a refusal; the handlers in `commands.py` validate, confirm and apply a plan.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import yaml

from .adminchat import AdminContext
from .sources import SOURCES, source_title


@dataclass
class SourcePlan:
    title: str
    add: list[dict[str, Any]]
    change: list[dict[str, Any]]
    reseed: list[dict[str, Any]]  # the changed ones whose fetch keys changed
    remove: list[str]
    settings: dict[str, Any] | None  # the new settings, None when they stay
    result: dict[str, Any]  # the section as it will be stored
    paused: dict[str, bool] = field(default_factory=dict)  # pause flags this import sets

    def changes(self) -> int:
        return len(self.add) + len(self.change) + len(self.remove) + (self.settings is not None)


@dataclass
class ImportPlan:
    sources: dict[str, SourcePlan]

    def changes(self) -> int:
        return sum(sp.changes() for sp in self.sources.values())

    def summary(self) -> list[str]:
        return [f"{sp.title}: adds {len(sp.add)}, changes {len(sp.change)}, "
                f"removes {len(sp.remove)}" + ("; settings changed" if sp.settings is not None
                                               else "") for sp in self.sources.values()]

    def summary_lines(self) -> list[str]:
        lines: list[str] = []
        for sp, head in zip(self.sources.values(), self.summary(), strict=True):
            lines.append(head)
            for sign, names in (("+", [w["name"] for w in sp.add]),
                                ("~", [w["name"] for w in sp.change]), ("-", sp.remove)):
                if names:
                    lines.append(f"  {sign} {', '.join(names)}")
            for flag, word in ((True, "paused"), (False, "resumed")):
                names = [n for n, paused in sp.paused.items() if paused is flag]
                if names:
                    lines.append(f"  {word}: {', '.join(names)}")
            if sp.reseed:
                lines.append("  seeded again silently: "
                             + ", ".join(w["name"] for w in sp.reseed))
        return lines


def parse_import(ctx: AdminContext, text: str) -> dict[str, dict[str, Any]] | None:
    refusal = "Not imported"
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        ctx.say(f"{refusal}: that is not valid YAML ({exc}).")
        return None
    if not isinstance(loaded, dict) or not loaded:
        ctx.say(f"{refusal}: expected Source sections ({', '.join(SOURCES)}) like the file "
                "/export sends.")
        return None
    if "telegram" in loaded:
        ctx.say(f"{refusal}: a 'telegram:' section cannot be imported; the chats are set with "
                "/chats and the bot token comes from the environment.")
        return None
    file: dict[str, dict[str, Any]] = {}
    for source, section in loaded.items():
        if source not in SOURCES:
            ctx.say(f"{refusal}: unknown section '{source}'; expected {', '.join(SOURCES)}.")
            return None
        if section is None:
            section = {}
        if not isinstance(section, dict):
            ctx.say(f"{refusal}: '{source}' must be key: value lines.")
            return None
        watches = section.get(SOURCES[source].watch_key) or []
        if not isinstance(watches, list) or not all(
                isinstance(w, dict) and isinstance(w.get("name"), str) and w["name"].strip()
                for w in watches):
            ctx.say(f"{refusal}: in '{source}', '{SOURCES[source].watch_key}' must be a list of "
                    "Watches that each have a 'name'.")
            return None
        names = [w["name"] for w in watches]
        if len(set(names)) != len(names):
            dup = next(n for n in names if names.count(n) > 1)
            ctx.say(f"{refusal}: in '{source}', the name '{dup}' is used twice.")
            return None
        bad = next((w["name"] for w in watches
                    if "paused" in w and not isinstance(w["paused"], bool)), None)
        if bad is not None:
            ctx.say(f"{refusal}: in '{source}', '{bad}': 'paused' must be true or false.")
            return None
        file[source] = {**section, SOURCES[source].watch_key: watches}
    return file


def plan_import(
    ctx: AdminContext, file: Mapping[str, Mapping[str, Any]], replace: bool
) -> ImportPlan | None:
    """What importing `file` would do to the stored Watches now. Never writes."""
    stored = ctx.store.all_sections()
    sources: dict[str, SourcePlan] = {}
    for source, section in file.items():
        key = SOURCES[source].watch_key
        current = stored.get(source, {})
        have = {w["name"]: w for w in current.get(key, [])}
        wanted = {w["name"]: {k: v for k, v in w.items() if k != "paused"}
                  for w in section[key]}
        flags = {w["name"]: w["paused"] for w in section[key] if "paused" in w}
        was_paused = ctx.store.paused_names(source)
        # absent `paused:` leaves a stored Watch as it is; a new Watch starts running
        paused = {n: f for n, f in flags.items() if f != (n in have and n in was_paused)}
        fetch = SOURCES[source].fetch_keys
        add = [w for n, w in wanted.items() if n not in have]
        change = [w for n, w in wanted.items() if n in have and (have[n] != w or n in paused)]
        reseed = [w for w in change
                  if any(have[w["name"]].get(k) != w.get(k) for k in fetch)]
        remove = [n for n in have if n not in wanted] if replace else []
        given = {k: v for k, v in section.items() if k != key}
        old = {k: v for k, v in current.items() if k != key}
        settings = given if given and given != old else None
        merged = [wanted.get(n, w) for n, w in have.items() if n not in remove]
        merged += add
        result = {**(settings if settings is not None else old), key: merged}
        sources[source] = SourcePlan(
            source_title(source), add, change, reseed, remove, settings, result,
            paused)
    return ImportPlan(sources)
