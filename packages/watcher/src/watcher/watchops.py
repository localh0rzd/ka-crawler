"""What pausing, renaming, changing and "post current matches" do to a Watch, shared by the
commands and the buttons of the Menu. Most return the sentence to tell the Admin chat."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from watchconfig import ConfigError

from .adminchat import AdminContext
from .progress import waiting_text
from .source import PostCurrent, Rename, Reseed, StatusMessage
from .sources import SOURCES, source_title


def get_path(watch: Mapping[str, Any], path: Sequence[str]) -> Any:
    """The value at the nested `path` of a raw Watch, None when unset."""
    value: Any = watch
    for key in path:
        value = value.get(key) if isinstance(value, Mapping) else None
    return value


def with_value(watch: Mapping[str, Any], path: Sequence[str], value: Any) -> dict[str, Any]:
    """A copy of the raw Watch with `value` at `path` (blocks on the way are created); None
    clears it: the key goes, and so does every block it leaves empty."""
    new = copy.deepcopy(dict(watch))
    parents: list[dict[str, Any]] = [new]
    for key in path[:-1]:
        child = parents[-1].get(key)
        if not isinstance(child, dict):
            if value is None:
                return new
            child = parents[-1][key] = {}
        parents.append(child)
    if value is None:
        parents[-1].pop(path[-1], None)
        for parent, key in zip(reversed(parents[:-1]), reversed(path[:-1]), strict=True):
            if parent[key] == {}:
                del parent[key]
    else:
        parents[-1][path[-1]] = value
    return new


@dataclass(frozen=True)
class Saved:
    reseeded: list[str]  # the fetch keys that changed and made the Source seed the Watch again
    checked: list[str]  # what the network and chat checks found (for the reply)


def save_watch(
    ctx: AdminContext, source: str, old: Mapping[str, Any], new: Mapping[str, Any],
    *, notify: bool = True,
) -> Saved:
    """Check the changed Watch like `/edit` does, store it and tell the Source (unless `notify` is
    off: the caller does after more changes to the store). A change to one of the Source's fetch
    keys reseeds it, unless it has never been seeded: there is nothing to reseed, and its first run
    must stay a first run. Raises ConfigError, saving nothing."""
    name = old["name"]
    checked = ctx.control.check_watch(source, {SOURCES[source].watch_key: [dict(new)]}, name)
    fetch = [k for k in SOURCES[source].fetch_keys if old.get(k) != new.get(k)]
    if fetch and ctx.store.first_run_pending(source, name):
        fetch = []
    ctx.store.upsert_watch(source, new)
    if notify:
        ctx.control.changed(source, *([Reseed(name)] if fetch else []))
    return Saved(fetch, list(checked))


@dataclass(frozen=True)
class Renamed:
    ok: bool
    text: str  # what to tell the user (empty: the change failed and was reported already)
    name: str  # the Watch's name now (the old one while the rename waits for a cycle to end)
    reason: str = ""  # why it failed, without the "Not renamed: " lead ("": reported already)


def rename_watch(
    ctx: AdminContext, source: str, old: Mapping[str, Any], new_name: str
) -> Renamed:
    """Rename a Watch, keeping its state (the Source does it between two cycles)."""
    old_name = old["name"]
    if new_name == old_name:
        return Renamed(True, "Nothing changed: that is already its name.", old_name)
    title = source_title(source)
    if any(w["name"] == new_name for w in ctx.store.watches(source)):
        reason = f"there is already a Watch '{new_name}' in {title}."
        return Renamed(False, f"Not renamed: {reason}", old_name, reason)
    try:  # the parser decides which names are valid
        ctx.control.check_section(source, {SOURCES[source].watch_key: [{**old, "name": new_name}]})
    except ConfigError as exc:
        return Renamed(False, f"Not renamed: {exc}", old_name, str(exc))
    ctx.control.changed(source, Rename(old_name, new_name))
    names = {w["name"] for w in ctx.store.watches(source)}
    if new_name in names:
        return Renamed(True, f"Renamed '{old_name}' to '{new_name}'. Its state, Posts and place "
                       "in the list are kept; nothing is posted again.", new_name)
    if old_name in names:
        if ctx.control.is_running(source):
            return Renamed(True, f"'{old_name}' is renamed to '{new_name}' after the current "
                           f"cycle of {title}, between two cycles. Its state, Posts and place "
                           "in the list are kept.", old_name)
        return Renamed(False, "", old_name)  # the change failed and was reported already
    return Renamed(False, "That Watch no longer exists.", old_name, "That Watch no longer exists.")


def set_paused(ctx: AdminContext, source: str, name: str, paused: bool) -> str:
    """Pause or resume the Watch (it exists); what to tell the user."""
    if (name in ctx.store.paused_names(source)) == paused:
        return f"'{name}' is already {'paused' if paused else 'running'}."
    ctx.store.set_paused(source, name, paused)
    ctx.control.changed(source)
    title = source_title(source)
    if paused:
        return (f"Paused '{name}': it is not polled and its Hearted Posts are not re-checked "
                "(hearts on them are still recorded). Its state is kept; Resume continues "
                "where it stopped.")
    if not ctx.store.is_enabled(source):
        return f"Resumed '{name}'. {title} is switched off; switch it on in /list."
    return (f"Resumed '{name}'. It continues without seeding again: what appeared while it "
            "was paused is judged like any new item.")


def post_current(ctx: AdminContext, source: str, watch: Mapping[str, Any]) -> str | None:
    """Ask for the matches that are online now to be posted at the next cycle. The answer is a
    status message of the Admin chat that the Source edits as it works (ticket 10); None when
    that is sent. Otherwise what to tell the user: the request was not made."""
    name = watch["name"]
    if name in ctx.store.paused_names(source):
        return f"'{name}' is paused; resume it first."
    if not ctx.control.is_running(source):
        return (f"{source_title(source)} is not running; switch it on in /list and press the "
                "button again.")
    message_id = ctx.hub.send_message(ctx.chat_id, waiting_text(name))
    status = None if message_id is None else StatusMessage(ctx.chat_id, message_id)
    ctx.control.changed(source, PostCurrent(name, status))  # pressing twice is one request
    return None


def add_watch(ctx: AdminContext, source: str, watch: Mapping[str, Any], *, paused: bool) -> list[str]:
    """Check a new Watch like `/add` does (the parser, then the network and chat checks), store
    it, paused or not, and tell the Source. Returns what the checks found; raises ConfigError,
    saving nothing."""
    lines = ctx.control.check_watch(source, {SOURCES[source].watch_key: [dict(watch)]},
                                    watch["name"])
    ctx.store.upsert_watch(source, watch)
    if paused:
        ctx.store.set_paused(source, watch["name"], True)
    ctx.control.changed(source)
    return lines


def awaits_start(ctx: AdminContext, source: str, name: str) -> bool:
    """A paused Watch whose first run is still to come: it asks to be started (posting what is
    online or silently) instead of resumed."""
    return (name in ctx.store.paused_names(source)
            and ctx.store.first_run_pending(source, name))


def start_watch(ctx: AdminContext, source: str, watch: Mapping[str, Any], backfill: bool) -> str:
    """Resume a paused Watch that has not run yet with `backfill` set as asked, so its first run
    posts what is online now or only records it; what to tell the user."""
    name = watch["name"]
    new = with_value(watch, ("backfill",), True if backfill else None)
    if new != dict(watch):
        save_watch(ctx, source, watch, new, notify=False)  # a first run: nothing to reseed
    ctx.store.set_paused(source, name, False)
    ctx.control.changed(source)  # after the unpausing: the Source reads the store
    note = (f"Started '{name}': its first run posts the matches that are online now (backfill)."
            if backfill else
            f"Started '{name}': its first run only records what is online now, nothing is "
            "posted for it.")
    if not ctx.store.is_enabled(source):
        note += f" {source_title(source)} is switched off; switch it on in /list."
    return note


def source_settings(ctx: AdminContext, source: str) -> dict[str, Any]:
    """The stored Source-level settings (the section's keys other than the Watch list)."""
    watch_key = SOURCES[source].watch_key
    section = ctx.store.all_sections().get(source, {})
    return {k: v for k, v in section.items() if k != watch_key}


def save_settings(ctx: AdminContext, source: str, new: Mapping[str, Any]) -> str:
    """Check the complete new settings of a Source like startup does, store them and tell the
    Source. Returns the sentence to tell the Admin chat; raises ConfigError, saving nothing."""
    watch_key = SOURCES[source].watch_key
    section = ctx.store.all_sections().get(source, {watch_key: []})
    ctx.control.check_section(source, {**new, watch_key: section[watch_key]})
    ctx.store.set_settings(source, new)
    ctx.control.changed(source)
    when = "at its next cycle" if ctx.control.is_running(source) else "when it starts"
    return f"{source_title(source)} settings saved; they apply {when}."
