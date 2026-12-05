"""What pausing and "post current matches" do to a Watch, shared by the buttons of the
`/list` messages and of the Menu. Each returns the sentence to tell the Admin chat."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .adminchat import AdminContext
from .source import PostCurrent
from .sources import source_title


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


def post_current(ctx: AdminContext, source: str, watch: Mapping[str, Any]) -> str:
    """Ask for the matches that are online now to be posted at the next cycle; what to tell
    the user."""
    name = watch["name"]
    if name in ctx.store.paused_names(source):
        return f"'{name}' is paused; resume it first."
    if not ctx.control.is_running(source):
        return (f"{source_title(source)} is not running; switch it on in /list and press the "
                "button again.")
    ctx.control.changed(source, PostCurrent(name))  # pressing twice is one
    return (f"'{name}' posts the matches that are online now and have no Post yet at its "
            "next cycle.")
