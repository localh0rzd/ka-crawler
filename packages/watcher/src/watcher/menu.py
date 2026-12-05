"""The Menu: one Admin chat message whose inline buttons lead Home -> Watches -> a Watch card,
rewritten in place on every press.

Extending it (later tickets add field buttons, prompts, screens):

    @menu.screen("name")                        # a screen: Home's [Settings], a picker, ...
    def _(ctx: AdminContext, args: Sequence[str]) -> Screen: ...

    @menu.watch_screen("more")                  # a screen about one Watch
    def _(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen: ...

    @menu.watch_action("pause")                 # a press that changes the Watch; the card
    def _(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> str: ...  # follows, with the note

    @menu.card_section(order=10)                # button rows on the Watch card
    def _(ctx: AdminContext, view: WatchView) -> list[list[Button]]: ...

A button is `menu_button("screen", *args)` (`m:<screen>:<args>`, within the 64 bytes of
`callback_data`); a Watch's button is `watch_button("screen", source, name, *args)`. A watch
screen or action re-reads the Watch first, so a removed or renamed Watch turns into "This Watch
no longer exists." with [⬅ Watches].
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from .adminchat import (
    AdminContext,
    Button,
    Dispatcher,
    encode_callback,
    find_watch,
    watch_token,
)
from .chatreport import chat_label, list_chats
from .sources import SOURCES, CardField, source_title
from .watchops import post_current, set_paused

VERB = "m"  # every Menu button is `m:<screen>:<args...>`
PAGE_SIZE = 20
UNSET = "—"

HOME = "home"
WATCHES = "wl"  # the Watches screen, arg: page
CARD = "wc"  # a Watch card, args: source, token
MORE = "wm"  # a Watch's More screen, args: source, token

STALE = "This Watch no longer exists."


@dataclass(frozen=True)
class Screen:
    text: str
    rows: Sequence[Sequence[Button]]


@dataclass(frozen=True)
class WatchView:
    """A Watch as it is stored right now (read again on every press)."""

    source: str
    watch: Mapping[str, Any]

    @property
    def name(self) -> str:
        return str(self.watch["name"])

    @property
    def token(self) -> str:
        return watch_token(self.name)


def menu_button(screen: str, *args: str) -> str:
    return encode_callback(VERB, screen, *args)


def watch_button(screen: str, view: WatchView, *args: str) -> str:
    return menu_button(screen, view.source, view.token, *args)


def back_button(screen: str, *args: str) -> Button:
    return ("⬅ Back", menu_button(screen, *args))


Action = Callable[[AdminContext, Sequence[str]], None]
Section = Callable[[AdminContext, WatchView], list[list[Button]]]


class Menu:
    def __init__(self) -> None:
        self._actions: dict[str, Action] = {}
        self._sections: list[tuple[int, Section]] = []

    # ---- registering ------------------------------------------------------------------------
    def action(self, name: str) -> Callable[[Action], Action]:
        """A button with no screen of its own (it does something, e.g. opens the /chats report)."""
        def register(handler: Action) -> Action:
            self._actions[name] = handler
            return handler
        return register

    def screen(self, name: str) -> Callable[[Callable[[AdminContext, Sequence[str]], Screen]],
                                            Callable[[AdminContext, Sequence[str]], Screen]]:
        def register(
            handler: Callable[[AdminContext, Sequence[str]], Screen]
        ) -> Callable[[AdminContext, Sequence[str]], Screen]:
            self._actions[name] = lambda ctx, args: ctx.show(*_unpack(handler(ctx, args)))
            return handler
        return register

    def watch_screen(self, name: str) -> Callable[
            [Callable[[AdminContext, WatchView, Sequence[str]], Screen]],
            Callable[[AdminContext, WatchView, Sequence[str]], Screen]]:
        def register(
            handler: Callable[[AdminContext, WatchView, Sequence[str]], Screen]
        ) -> Callable[[AdminContext, WatchView, Sequence[str]], Screen]:
            def run(ctx: AdminContext, args: Sequence[str]) -> None:
                view = self._read(ctx, args)
                ctx.show(*_unpack(handler(ctx, view, args[2:]) if view else _stale(ctx)))
            self._actions[name] = run
            return handler
        return register

    def watch_action(self, name: str) -> Callable[
            [Callable[[AdminContext, WatchView, Sequence[str]], str]],
            Callable[[AdminContext, WatchView, Sequence[str]], str]]:
        """A press that changes the Watch: the handler returns a note, and the card (read
        again) is shown with the note on top."""
        def register(
            handler: Callable[[AdminContext, WatchView, Sequence[str]], str]
        ) -> Callable[[AdminContext, WatchView, Sequence[str]], str]:
            def run(ctx: AdminContext, args: Sequence[str]) -> None:
                view = self._read(ctx, args)
                if view is None:
                    ctx.show(*_unpack(_stale(ctx)))
                    return
                note = handler(ctx, view, args[2:])
                ctx.show(*_unpack(self.card(ctx, view.source, view.name, note)))
            self._actions[name] = run
            return handler
        return register

    def card_section(self, order: int) -> Callable[[Section], Section]:
        """Button rows of the Watch card; sections are placed by ascending `order`."""
        def register(section: Section) -> Section:
            self._sections.append((order, section))
            self._sections.sort(key=lambda entry: entry[0])
            return section
        return register

    # ---- opening ----------------------------------------------------------------------------
    def open(self, ctx: AdminContext, screen: str, *args: str) -> None:
        """Send a screen as a new message (a command; no pressed button to edit)."""
        self._actions[screen](replace(ctx, message_id=None), args)

    def open_card(self, ctx: AdminContext, source: str, name: str) -> None:
        self.open(ctx, CARD, source, watch_token(name))

    def card(self, ctx: AdminContext, source: str, name: str, note: str = "") -> Screen:
        """The card of the Watch `name` (it exists), with `note` on top."""
        watch = next(w for w in ctx.store.watches(source) if w["name"] == name)
        view = WatchView(source, watch)
        rows = [row for _, section in self._sections for row in section(ctx, view)]
        rows.append([("⬅ Watches", menu_button(WATCHES, str(_page_of(ctx, source, name))))])
        return Screen((f"{note}\n\n" if note else "") + card_text(ctx, view), rows)

    def _read(self, ctx: AdminContext, args: Sequence[str]) -> WatchView | None:
        source, token = args[0], args[1]
        watch = find_watch(ctx.store.all_sections(), source, token)
        return WatchView(source, watch) if watch is not None else None

    # ---- the Dispatcher ---------------------------------------------------------------------
    def handle(self, ctx: AdminContext, args: Sequence[str]) -> None:
        action = self._actions.get(args[0]) if args else None
        if action is None:
            ctx.say("This button is no longer valid.")
            return
        action(ctx, args[1:])


def _unpack(screen: Screen) -> tuple[str, Sequence[Sequence[Button]]]:
    return screen.text, screen.rows


def _stale(ctx: AdminContext) -> Screen:
    return Screen(STALE, [[("⬅ Watches", menu_button(WATCHES, "0"))]])


# ---- the Watches screen -------------------------------------------------------------------------
def _flat_watches(ctx: AdminContext) -> list[tuple[str, Mapping[str, Any], bool]]:
    """Every Watch of every Source: grouped by Source, in order, with its paused flag."""
    sections = ctx.store.all_sections()
    flat = []
    for source, spec in SOURCES.items():
        paused = ctx.store.paused_names(source)
        flat += [(source, w, w["name"] in paused) for w in sections.get(source, {}).get(spec.watch_key, [])]
    return flat


def _page_of(ctx: AdminContext, source: str, name: str) -> int:
    for index, (src, watch, _) in enumerate(_flat_watches(ctx)):
        if (src, watch["name"]) == (source, name):
            return index // PAGE_SIZE
    return 0


def watches_screen(ctx: AdminContext, page: int) -> Screen:
    flat = _flat_watches(ctx)
    pages = max(1, -(-len(flat) // PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    stored = ctx.store.all_sections()
    enabled = ctx.store.enabled_sections()
    lines = []
    switches: list[Button] = []
    for source, spec in SOURCES.items():
        if source not in stored:
            continue
        mine = [paused for src, _, paused in flat if src == source]
        on = source in enabled
        summary = (f"{len(mine)} Watch{'es' if len(mine) != 1 else ''}"
                   f"{f', {sum(mine)} paused' if any(mine) else ''}" if mine else "no Watches")
        lines.append(f"{spec.title}{'' if on else ' (off)'}: {summary}")
        switches.append((f"Switch {'off' if on else 'on'} {spec.title}",
                         encode_callback("source", source, "off" if on else "on")))
    if not flat:
        text = "No Watches yet.\n" + "\n".join(lines) if lines else "No Watches yet."
    else:
        text = "Watches\n" + "\n".join(lines) + (f"\nPage {page + 1} of {pages}" if pages > 1 else "")
    rows: list[list[Button]] = []
    for source, watch, paused in flat[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
        label = f"{SOURCES[source].tag} · {watch['name']}{' ⏸' if paused else ''}"
        rows.append([(label, menu_button(CARD, source, watch_token(watch["name"])))])
    if pages > 1:
        nav: list[Button] = []
        if page > 0:
            nav.append(("◀", menu_button(WATCHES, str(page - 1))))
        if page < pages - 1:
            nav.append(("▶", menu_button(WATCHES, str(page + 1))))
        rows.append(nav)
    rows += [[button] for button in switches]
    rows.append([back_button(HOME)])
    return Screen(text, rows)


# ---- the Watch card -----------------------------------------------------------------------------
def field_value(watch: Mapping[str, Any], field: CardField) -> str:
    """How the card shows one field: its value, "—" when unset, or the default."""
    value: Any = watch
    for key in field.path:
        value = value.get(key) if isinstance(value, Mapping) else None
    if value is None or value == [] or value == {}:
        return f"{field.default} (default)" if field.default is not None else UNSET
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    return f"{value}{field.unit}"


def card_text(ctx: AdminContext, view: WatchView) -> str:
    spec = SOURCES[view.source]
    paused = view.name in ctx.store.paused_names(view.source)
    chat_id = view.watch.get("chat_id")
    chat = (chat_label(ctx.store, chat_id) if chat_id is not None
            else _default_chat(ctx))
    lines = [f"{spec.title} Watch '{view.name}'" + (" ⏸ paused" if paused else ""),
             f"Chat: {chat}", ""]
    lines += [f"{field.label}: {field_value(view.watch, field)}" for field in spec.card_fields]
    return "\n".join(lines)


def _default_chat(ctx: AdminContext) -> str:
    default = ctx.store.default_chat_id()
    return f"default ({chat_label(ctx.store, default)})" if default is not None else "default"


# ---- registering the screens --------------------------------------------------------------------
def register(d: Dispatcher) -> Menu:
    """Add the Menu's commands and buttons to the Dispatcher; returns the Menu for the
    commands that open one of its screens."""
    menu = Menu()
    d.callback(VERB)(menu.handle)

    @menu.screen(HOME)
    def _home(ctx: AdminContext, args: Sequence[str]) -> Screen:
        return Screen("Menu. /help lists the commands.", [
            [("Watches", menu_button(WATCHES, "0")), ("Add Watch", menu_button("add"))],
            [("Chats", menu_button("chats")), ("Settings", menu_button("settings"))],
        ])

    @menu.screen(WATCHES)
    def _watches(ctx: AdminContext, args: Sequence[str]) -> Screen:
        return watches_screen(ctx, int(args[0]) if args and args[0].isdigit() else 0)

    @menu.screen("add")
    def _add(ctx: AdminContext, args: Sequence[str]) -> Screen:
        return Screen(
            f"Add a Watch with /add <source>, <source> one of {', '.join(SOURCES)}, and the "
            "Watch as YAML (one entry of the config's list) in the same message.",
            [[back_button(HOME)]])

    @menu.screen("settings")
    def _settings(ctx: AdminContext, args: Sequence[str]) -> Screen:
        return Screen(
            "Show or change a Source's settings with /settings <source>, <source> one of "
            f"{', '.join(SOURCES)}.", [[back_button(HOME)]])

    @menu.action("chats")
    def _chats(ctx: AdminContext, args: Sequence[str]) -> None:
        list_chats(ctx)

    @menu.watch_screen(CARD)
    def _card(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        return menu.card(ctx, view.source, view.name)

    @menu.watch_screen(MORE)
    def _more(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        token = view.token
        return Screen(f"More for {source_title(view.source)} Watch '{view.name}'", [
            [("Edit as YAML", encode_callback("edityaml", view.source, token))],
            [("Remove", encode_callback("remove", view.source, token))],
            [back_button(CARD, view.source, token)],
        ])

    @menu.watch_action("pause")
    def _pause(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> str:
        return set_paused(ctx, view.source, view.name, True)

    @menu.watch_action("resume")
    def _resume(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> str:
        return set_paused(ctx, view.source, view.name, False)

    @menu.watch_action("post")
    def _post(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> str:
        return post_current(ctx, view.source, view.watch)

    @menu.card_section(order=100)
    def _actions(ctx: AdminContext, view: WatchView) -> list[list[Button]]:
        paused = view.name in ctx.store.paused_names(view.source)
        toggle = ("Resume", "resume") if paused else ("Pause", "pause")
        return [
            [(toggle[0], watch_button(toggle[1], view)),
             ("Post current matches", watch_button("post", view))],
            [("Change chat", encode_callback("chgchat", view.source, view.token)),
             ("More ▸", watch_button(MORE, view))],
        ]

    @d.command("menu", "open the menu: buttons for the Watches and their settings")
    def _menu_command(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        menu.open(ctx, HOME)

    d.command("start", "")(_menu_command)  # what Telegram sends when a chat with the bot is opened
    return menu
