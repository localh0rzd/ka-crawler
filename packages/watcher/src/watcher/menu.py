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

    @menu.screen_section(MATCH, order=10)       # button rows of another Watch screen (the
    def _(ctx: AdminContext, view: WatchView) -> list[list[Button]]: ...  # Match screen)

    @menu.watch_prompt("name")                  # a press that asks for text: the reply goes to
    def _(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Ask: ...  # `Ask.apply`

    @menu.prompt_action("clear")                # a button on such a prompt (e.g. [Clear])
    def _(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Done: ...

Toggles and choices are declared per Source (`ToggleField`, `ChoiceField`, `MultiField` in `sources.py`) and need no
code here; a `watch_screen` or `watch_action` handler may raise `Refused`, or let a `ConfigError` of `save_watch` rise, to answer with a toast and leave the screen.

Replies (spec 4, 6): `Ask.text` names the field and its current value; `Ask.apply(ctx, view,
reply)` returns `Done(note)` (saved: the prompt, the old card and the reply are deleted and the
card is sent fresh at the bottom with the note; `Done.name` when the Watch got a new name;
`Done.screen` builds another screen of the re-read Watch to send in place of the card) or
raises `Refused(reason)` / `ConfigError` (nothing saved: the reason and a fresh prompt follow).
`save_watch` in `watchops.py` validates, stores and tells the Source. Single values of a Source
are declared as `ValueField`s in `sources.py` and need no code here.

One live Menu message: the Admin chat has exactly one (`Prompts.live`). A Menu screen sent as a
new message (a command, a finished prompt, `finish`) deletes the previous one (its keyboard is
stripped when Telegram refuses); a press edits its message in place. The commands that open the
Menu (/menu, /start, /list, /edit, /add, /settings without arguments, /cancel) are deleted, and
so is an invalid or expired reply. Home lists a line per Source (Watches, paused) and the
default and Hearted chats. Every screen below Home ends with one `footer` row: [⬅ Back] to the
parent, [↩ Card] on screens deeper than the card (unless Back goes there), [🏠 Menu] to Home.
Screens: Chat (✅ on the current choice), Remove (confirm, then a result) and Edit as YAML are
in place too; an invalid or outdated button answers with a toast. [Chats] on Home sends the chat
list (one message per Known chat, `chatreport.list_chats`) below Home, which stays the live Menu
message; the list is deleted by the next list, a new Menu message or the next Menu screen edited
in place (pressing a button on a list entry keeps it).

A button is `menu_button("screen", *args)` (`m:<screen>:<args>`, within the 64 bytes of
`callback_data`); a Watch's button is `watch_button("screen", source, name, *args)`. A watch
screen or action re-reads the Watch first, so a removed or renamed Watch turns into "This Watch
no longer exists." with [⬅ Watches].
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from watchconfig import ConfigError

from .adminchat import (
    INVALID,
    AdminContext,
    Button,
    Dispatcher,
    encode_callback,
    find_watch,
    watch_token,
)
from .chatreport import (
    GROUP_TYPES, apply_hearted, chat_label, find_known, hearted_refusal, hearted_set_text,
    hearted_target, list_chats,
)
from .source import CategoryNode, Place
from .sources import (
    SOURCES,
    CardField,
    CategoryField,
    LocationField,
    ChoiceField,
    MultiField,
    TermField,
    TermGroup,
    ToggleField,
    SettingField,
    SourceSpec,
    ValueField,
    source_title,
)
from .watchops import (
    add_watch,
    awaits_start,
    forget_watch,
    get_path,
    move_watch_chat,
    post_current,
    remove_confirmation_text,
    rename_watch,
    save_settings,
    save_watch,
    set_paused,
    source_settings,
    start_watch,
    switch_source,
    with_value,
    yaml_text,
)

VERB = "m"  # every Menu button is `m:<screen>:<args...>`
PAGE_SIZE = 20
UNSET = "—"

HOME = "home"
WATCHES = "wl"  # the Watches screen, arg: page
CARD = "wc"  # a Watch card, args: source, token
MORE = "wm"  # a Watch's More screen, args: source, token
MATCH = "wx"  # a Watch's Match screen, args: source, token
VALUE = "vf"  # ask for a ValueField, args: source, token, field code
VALUE_CLEAR = "vc"  # [Clear] on its prompt
TOGGLE = "tg"  # flip an on/off field, args: source, token, field code
CHOICE = "cy"  # move a choice field to its next option, args: source, token, field code
MATCH_CHOICE = "cm"  # the same for a choice field of the Match screen (which stays shown)
MULTI = "mf"  # a multi-select screen, args: source, token, field code
MULTI_FLIP = "mt"  # flip one option of it, args: source, token, field code, option
MULTI_DEFAULT = "md"  # [Default] on it: clear the key
TERMS = "tl"  # a term-list screen, args: source, token, field code
TERM_DEL = "td"  # [❌ term] on it, args: source, token, field code, index
TERM_CLEAR = "tc"  # [Clear all], args: source, token, field code
TERM_ADD = "ta"  # [Add]: ask for comma-separated terms, args: source, token, field code
TERM_GROUP = "tp"  # a TermGroup screen (Groups ▸), args: source, token, group code
NAME = "wn"  # ask for a new name, args: source, token
ADD = "add"  # the Add Watch screen: a button per Source
ADD_SOURCE = "as"  # a Source was chosen: ask for the new Watch's name, args: source
SETTINGS = "settings"  # the Settings screen: a button per Source that has settings
SETTINGS_SOURCE = "ss"  # one Source's settings card, args: source
SETTING = "sv"  # ask for one setting, args: source, field code
SETTING_CLEAR = "sc"  # [Clear] on its prompt
HEARTED = "hc"  # the Hearted chat screen (Settings): the current choice and a button per candidate
HEARTED_SET = "hs"  # a candidate was chosen, args: chat id
HEARTED_UNSET = "hu"  # [Unset]
LOCATION = "lc"  # [Location]: ask for a city, args: source, token
LOCATION_NATIONWIDE = "ln"  # [Nationwide] on that prompt
LOCATION_PICK = "lp"  # a suggested place, args: source, token, offer key, index
LOCATION_AGAIN = "la"  # [Type again] under the suggestions, args: source, token, offer key
LOCATION_RADIUS = "lq"  # a radius for the picked place, args: source, token, key, index, km
RADIUS = "rs"  # the Radius screen, args: source, token
RADIUS_SET = "rv"  # one radius of it, args: source, token, km
CATS = "ct"  # the Categories screen, args: source, token
CATS_BROWSE = "cb"  # a level of the category tree, args: source, token, category id ("0": the top)
CATS_SET = "cs"  # [Include] / [Exclude] of the level, args: source, token, "i" | "x", category id
CATS_DEL = "cd"  # [❌ category] on the Categories screen, args: source, token, "i" | "x", id
CATS_ADD = "ca"  # [Add by id]: ask for comma-separated ids, args: source, token
CATS_CLEAR = "cx"  # [Clear all] on the Categories screen: both lists go, args: source, token
START = "st"  # [▶ Start] of a paused Watch that has not run: post current matches or silently
START_GO = "sg"  # args: source, token, "post" | "quiet"
CHAT = "ch"  # a Watch's Chat screen: the current choice and a button per usable chat
CHAT_SET = "cq"  # a chat was chosen, args: source, token, chat id | "default"
REMOVE = "rm"  # the in-place confirmation of removing a Watch (More ▸ Remove)
REMOVE_GO = "rg"  # [Confirm remove], args: source, token
EDITYAML = "ey"  # the Watch as YAML (More ▸ Edit as YAML)

STALE = "This Watch no longer exists."


@dataclass(frozen=True)
class Screen:
    text: str
    rows: Sequence[Sequence[Button]]
    html: bool = False  # `text` is Telegram HTML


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


HOME_BUTTON: Button = ("🏠 Menu", menu_button("home"))


def footer(back: str, *args: str, view: WatchView | None = None) -> list[Button]:
    """The last row of every screen below Home: [⬅ Back] to its parent `back` (with `args`),
    [↩ Card] to the Watch's card when the screen is deeper than the card (`view`) and Back does
    not go there already, and [🏠 Menu]."""
    row = [back_button(back, *args)]
    if view is not None and back != CARD:
        row.append(("↩ Card", watch_button(CARD, view)))
    return [*row, HOME_BUTTON]


class Refused(Exception):
    """A reply that cannot be used (the text says why): nothing is saved, the prompt is asked
    again."""


@dataclass(frozen=True)
class Done:
    """A reply that was saved: `note` is shown on top of the fresh card; `name` the Watch's
    name now when it changed."""

    note: str
    name: str | None = None
    screen: Callable[[WatchView], Screen] | None = None  # sent instead of the card
    screen_name: str | None = None  # the Menu screen it is (`TERMS`, ...), for its prompts


@dataclass(frozen=True)
class Ask:
    text: str  # the prompt: the field and its current value
    apply: Callable[[AdminContext, WatchView, str], Done]
    buttons: Sequence[Sequence[Button]] = ()  # above [Cancel], e.g. [Clear]


Action = Callable[[AdminContext, Sequence[str]], None]
Section = Callable[[AdminContext, WatchView], list[list[Button]]]


class Menu:
    def __init__(self) -> None:
        self._actions: dict[str, Action] = {}
        self._sections: dict[str, list[tuple[int, Section]]] = {}
        # the places offered under a Location prompt: key -> (places, the card they are for)
        self._offers: dict[str, tuple[list[Place], int | None]] = {}
        self._offer_count = 0
        # a Source's category tree, fetched when first needed and kept for the process's life
        self._trees: dict[str, dict[int, CategoryNode]] = {}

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
            def run(ctx: AdminContext, args: Sequence[str]) -> None:
                _show(ctx, handler(ctx, args))
            self._actions[name] = run
            return handler
        return register

    def watch_screen(self, name: str) -> Callable[
            [Callable[[AdminContext, WatchView, Sequence[str]], Screen]],
            Callable[[AdminContext, WatchView, Sequence[str]], Screen]]:
        def register(
            handler: Callable[[AdminContext, WatchView, Sequence[str]], Screen]
        ) -> Callable[[AdminContext, WatchView, Sequence[str]], Screen]:
            def run(ctx: AdminContext, args: Sequence[str]) -> None:
                view = self.read(ctx, args)
                try:
                    screen = handler(ctx, view, args[2:]) if view else _stale()
                except (Refused, ConfigError) as exc:  # a toast; the screen stays, nothing saved
                    ctx.answer(str(exc))
                    return
                _show(ctx, screen)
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
                view = self.read(ctx, args)
                if view is None:
                    _show_stale(ctx)
                    return
                try:
                    note = handler(ctx, view, args[2:])
                except (Refused, ConfigError) as exc:  # a toast; the card stays, nothing saved
                    ctx.answer(str(exc))
                    return
                ctx.screen = _screen_key(CARD, args)  # a redraw of the card: the same screen
                _show(ctx, self.card(ctx, view.source, view.name, note))
            self._actions[name] = run
            return handler
        return register

    def card_section(self, order: int) -> Callable[[Section], Section]:
        """Button rows of the Watch card; sections are placed by ascending `order`."""
        return self.screen_section(CARD, order)

    def screen_section(self, screen: str, order: int) -> Callable[[Section], Section]:
        """Button rows of a Watch screen that is built from sections (the card, the Match
        screen); `screen_rows` collects them by ascending `order`."""
        def register(section: Section) -> Section:
            sections = self._sections.setdefault(screen, [])
            sections.append((order, section))
            sections.sort(key=lambda entry: entry[0])
            return section
        return register

    def screen_rows(self, screen: str, ctx: AdminContext, view: WatchView) -> list[list[Button]]:
        return [row for _, section in self._sections.get(screen, []) for row in section(ctx, view)]

    def watch_prompt(self, name: str) -> Callable[
            [Callable[[AdminContext, WatchView, Sequence[str]], Ask]],
            Callable[[AdminContext, WatchView, Sequence[str]], Ask]]:
        """A press that asks for text: the handler returns the `Ask`; the prompt is sent below
        the card and the reply goes to `Ask.apply`. Raise `Refused` to answer with a toast."""
        def register(
            handler: Callable[[AdminContext, WatchView, Sequence[str]], Ask]
        ) -> Callable[[AdminContext, WatchView, Sequence[str]], Ask]:
            def run(ctx: AdminContext, args: Sequence[str]) -> None:
                view = self.read(ctx, args)
                if view is None:
                    _show_stale(ctx)
                    return
                try:
                    ask = handler(ctx, view, args[2:])
                except (Refused, ConfigError) as exc:
                    ctx.answer(str(exc))
                    return
                self._ask(ctx, view.source, view.name, ask, ctx.message_id)
            self._actions[name] = run
            return handler
        return register

    def prompt_action(self, name: str) -> Callable[
            [Callable[[AdminContext, WatchView, Sequence[str]], Done]],
            Callable[[AdminContext, WatchView, Sequence[str]], Done]]:
        """A button on a prompt (e.g. [Clear]) that settles it without a reply: the handler
        returns the `Done`; the prompt and the old card are replaced like after a reply."""
        def register(
            handler: Callable[[AdminContext, WatchView, Sequence[str]], Done]
        ) -> Callable[[AdminContext, WatchView, Sequence[str]], Done]:
            def run(ctx: AdminContext, args: Sequence[str]) -> None:
                view = self.read(ctx, args)
                if view is None:
                    _show_stale(ctx)
                    return
                prompt = ctx.prompts.take(ctx.message_id) if ctx.message_id is not None else None
                try:
                    done = handler(ctx, view, args[2:])
                except (Refused, ConfigError) as exc:
                    ctx.answer(str(exc))
                    return
                self.finish(ctx, view.source, done.name or view.name, done.note,
                            ctx.message_id, prompt.card_id if prompt else None,
                            screen=done.screen, screen_name=done.screen_name)
            self._actions[name] = run
            return handler
        return register

    def _ask(self, ctx: AdminContext, source: str, name: str, ask: Ask, card_id: int | None) -> None:
        def on_reply(reply: AdminContext, text: str) -> None:
            prompt = reply.prompt
            assert prompt is not None
            watch = _by_name(reply, source, name)
            if watch is None:
                reply.delete(prompt.message_id)
                _say_stale(reply)
                return
            try:
                done = ask.apply(reply, WatchView(source, watch), text)
            except (Refused, ConfigError) as exc:  # the reply goes too: only the new prompt stays
                reply.delete(prompt.message_id)
                reply.delete(reply.reply_id)
                reply.ask(f"Not changed: {exc}\n\n{ask.text}", on_reply,
                          card_id=prompt.card_id, buttons=ask.buttons)
                return
            self.finish(reply, source, done.name or name, done.note,
                        prompt.message_id, prompt.card_id, reply.reply_id,
                        screen=done.screen, screen_name=done.screen_name)

        ctx.ask(ask.text, on_reply, card_id=card_id, buttons=ask.buttons)

    def finish(
        self, ctx: AdminContext, source: str, name: str, note: str, *replaced: int | None,
        screen: Callable[[WatchView], Screen] | None = None, screen_name: str | None = None
    ) -> None:
        """After an accepted answer: the card of the Watch (or `screen`, named `screen_name`,
        of the re-read Watch) is sent fresh at the bottom as the live Menu message with the
        note, then the messages it replaces (the prompt, the old card, the reply) are deleted."""
        watch = _by_name(ctx, source, name)
        if watch is None:
            _say_stale(ctx)
        else:
            sent = (screen(WatchView(source, watch)) if screen
                    else self.card(ctx, source, name, note))
            key = _screen_key(screen_name or CARD, [source, watch_token(name)]) if (
                screen_name or not screen) else None
            ctx.say(sent.text, html_text=sent.html, buttons=sent.rows, screen=key, menu=True)
        for message_id in replaced:
            ctx.delete(message_id)

    # ---- opening ----------------------------------------------------------------------------
    def open(self, ctx: AdminContext, screen: str, *args: str) -> None:
        """Send a screen as a new message, the live Menu message (a command; no pressed button
        to edit)."""
        ctx.message_id = None
        ctx.screen = _screen_key(screen, args)
        self._actions[screen](ctx, args)

    def open_home(self, ctx: AdminContext, note: str = "") -> None:
        """Send Home as the live Menu message, `note` on top."""
        ctx.message_id = None
        ctx.screen = _screen_key(HOME, [])
        _show(ctx, home_screen(ctx, note))

    def open_card(self, ctx: AdminContext, source: str, name: str) -> None:
        self.open(ctx, CARD, source, watch_token(name))

    def card(self, ctx: AdminContext, source: str, name: str, note: str = "") -> Screen:
        """The card of the Watch `name` (it exists), with `note` on top."""
        watch = _by_name(ctx, source, name)
        assert watch is not None
        view = WatchView(source, watch)
        rows = self.screen_rows(CARD, ctx, view)
        rows.append([("⬅ Watches", menu_button(WATCHES, str(_page_of(ctx, source, name)))),
                     HOME_BUTTON])
        return Screen((f"{note}\n\n" if note else "") + card_text(ctx, view), rows)

    def remember_offer(self, places: list[Place], card_id: int | None) -> str:
        """Remember the places offered under a prompt; the key goes into their buttons."""
        self._offer_count += 1
        key = format(self._offer_count, "x")
        self._offers[key] = (places, card_id)
        while len(self._offers) > OFFERS_KEPT:
            del self._offers[next(iter(self._offers))]
        return key

    def offer(self, key: str) -> tuple[list[Place], int | None] | None:
        """The places offered under `key` and the card they are for; None once it expired."""
        return self._offers.get(key)

    def take_offer(self, key: str) -> tuple[list[Place], int | None] | None:
        """Like `offer`, and forget it."""
        return self._offers.pop(key, None)

    def tree(self, ctx: AdminContext, source: str) -> dict[int, CategoryNode]:
        """The Source's category tree, fetched once (a failed fetch is not remembered); raises
        `ConfigError`."""
        if source not in self._trees:
            self._trees[source] = ctx.control.category_tree(source)
        return self._trees[source]

    def read(self, ctx: AdminContext, args: Sequence[str]) -> WatchView | None:
        source, token = args[0], args[1]
        watch = find_watch(ctx.store.all_sections(), source, token)
        return WatchView(source, watch) if watch is not None else None

    # ---- the Dispatcher ---------------------------------------------------------------------
    def handle(self, ctx: AdminContext, args: Sequence[str]) -> None:
        action = self._actions.get(args[0]) if args else None
        if action is None:
            ctx.answer(INVALID)
            return
        ctx.screen = _screen_key(args[0], args[1:]) if args else None
        try:
            action(ctx, args[1:])
        except (Refused, ConfigError) as exc:  # a toast; the screen stays as it is
            ctx.answer(str(exc))


def _screen_key(name: str, args: Sequence[str]) -> str:
    """The identity of what a press shows: the screen and its Watch (a Source and a token);
    buttons that redraw the same screen share it, so a prompt asked there survives them."""
    return ":".join([name, *args[:2]])


def _arg(args: Sequence[str], index: int) -> str:
    """One argument of a button, "" when it has fewer."""
    return args[index] if len(args) > index else ""


def _number(args: Sequence[str], index: int) -> int:
    """One numeric argument of a button, -1 when it is missing or not a number."""
    arg = _arg(args, index)
    return int(arg) if arg.isdigit() else -1


class _Coded(Protocol):
    @property
    def code(self) -> str: ...


def _by_code[F: _Coded](fields: Iterable[F], code: str) -> F:
    """The field with this `code`; Refused when a button outlived it."""
    for field in fields:
        if field.code == code:
            return field
    raise Refused(INVALID)


def _show(ctx: AdminContext, screen: Screen) -> None:
    ctx.show(screen.text, screen.rows, html_text=screen.html)


def _by_name(ctx: AdminContext, source: str, name: str) -> Mapping[str, Any] | None:
    return next((w for w in ctx.store.watches(source) if w["name"] == name), None)


def _stale() -> Screen:
    return Screen(STALE, [[("⬅ Watches", menu_button(WATCHES, "0")), HOME_BUTTON]])


def _show_stale(ctx: AdminContext) -> None:
    _show(ctx, _stale())


def _say_stale(ctx: AdminContext) -> None:
    """After a reply to a Watch that is gone: the stale screen as the live Menu message; the
    reply goes."""
    screen = _stale()
    ctx.say(screen.text, buttons=screen.rows, menu=True)
    ctx.delete(ctx.reply_id)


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


def _source_line(spec: SourceSpec, paused: Sequence[bool], on: bool) -> str:
    """One line about a Source: its Watch count and how many are paused."""
    summary = (f"{len(paused)} Watch{'es' if len(paused) != 1 else ''}"
               f"{f', {sum(paused)} paused' if any(paused) else ''}" if paused else "no Watches")
    return f"{spec.title}{'' if on else ' (off)'}: {summary}"


def home_screen(ctx: AdminContext, note: str = "") -> Screen:
    """Home: a line per Source (Watches, paused), the default chat and the Hearted chat, then
    the buttons."""
    flat = _flat_watches(ctx)
    enabled = ctx.store.enabled_sections()
    lines = [_source_line(spec, [paused for src, _, paused in flat if src == source],
                          source in enabled) for source, spec in SOURCES.items()]
    default = ctx.store.chat_settings().get("default_chat_id")
    hearted = ctx.store.hearted_chat()
    lines.append("Default chat: " + (chat_label(ctx.store, default) if default is not None
                                     else "not set"))
    lines.append("Hearted chat: " + (chat_label(ctx.store, hearted.chat_id) if hearted is not None
                                     else "not set"))
    text = (f"{note}\n\n" if note else "") + "Menu\n" + "\n".join(lines) + "\n/help lists the commands."
    return Screen(text, [
        [("Watches", menu_button(WATCHES, "0")), ("Add Watch", menu_button(ADD))],
        [("Chats", menu_button("chats")), ("Settings", menu_button(SETTINGS))],
    ])


def watches_screen(ctx: AdminContext, page: int, note: str = "") -> Screen:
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
        lines.append(_source_line(spec, mine, on))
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
    rows.append(footer(HOME))
    return Screen((f"{note}\n\n" if note else "") + text, rows)


# ---- the Watch card -----------------------------------------------------------------------------
def field_value(watch: Mapping[str, Any], field: CardField) -> str:
    """How the card shows one field: its value, "—" when unset, or the default."""
    value = get_path(watch, field.path)
    if value is None or value == [] or value == {}:
        return f"{field.default} (default)" if field.default is not None else UNSET
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    return f"{value}{field.unit}"


def _shown(watch: Mapping[str, Any], field: CardField) -> bool:
    return not field.only_set or get_path(watch, field.path) is not None


def card_text(ctx: AdminContext, view: WatchView) -> str:
    spec = SOURCES[view.source]
    paused = view.name in ctx.store.paused_names(view.source)
    chat_id = view.watch.get("chat_id")
    chat = (chat_label(ctx.store, chat_id) if chat_id is not None
            else _default_chat(ctx))
    lines = [f"{spec.title} Watch '{view.name}'" + (" ⏸ paused" if paused else ""),
             f"Chat: {chat}", ""]
    lines += [f"{field.label}: {field_value(view.watch, field)}"
              for field in spec.card_fields if _shown(view.watch, field)]
    return "\n".join(lines)


def _default_chat(ctx: AdminContext) -> str:
    default = ctx.store.default_chat_id()
    return f"default ({chat_label(ctx.store, default)})" if default is not None else "default"


# ---- single values ------------------------------------------------------------------------------
def _value_field(source: str, code: str) -> ValueField:
    return _by_code(SOURCES[source].value_fields, code)


def _value_rows(view: WatchView, group: str) -> list[list[Button]]:
    buttons = [(field.label, watch_button(VALUE, view, field.code))
               for field in SOURCES[view.source].value_fields if field.group == group]
    return [buttons[i:i + 3] for i in range(0, len(buttons), 3)]


def _parse_value(field: ValueField | SettingField, reply: str) -> str | int | float:
    text = reply.strip()
    if not text:
        raise Refused(f"{field.label} cannot be empty.")
    if isinstance(field, ValueField) and field.kind == "text":
        return text
    try:
        number = float(text.replace(",", "."))
    except ValueError:
        raise Refused(f"'{text}' is not a number.") from None
    if not math.isfinite(number):
        raise Refused(f"'{text}' is not a number.")
    return int(number) if number.is_integer() else number


# ---- toggles and choices ------------------------------------------------------------------------
def _toggle_field(source: str, code: str) -> ToggleField:
    return _by_code(SOURCES[source].toggle_fields, code)


def _multi_field(source: str, code: str) -> MultiField:
    return _by_code(SOURCES[source].multi_fields, code)


def _is_on(watch: Mapping[str, Any], field: ToggleField) -> bool:
    return get_path(watch, field.path) is True


def _choice_field(source: str, code: str) -> ChoiceField:
    return _by_code(SOURCES[source].choice_fields, code)


def _current_choice(watch: Mapping[str, Any], field: ChoiceField) -> str:
    """The stored option; unset, or a value that is no option, reads as the default."""
    value = get_path(watch, field.path)
    return value if value in dict(field.options) else field.default


def _next_choice(watch: Mapping[str, Any], field: ChoiceField) -> str:
    values = [value for value, _ in field.options]
    return values[(values.index(_current_choice(watch, field)) + 1) % len(values)]


def _chosen_choice(view: WatchView, field: ChoiceField) -> dict[str, Any]:
    """The Watch with the field moved to its next option; the default is the absent key (and
    its emptied blocks), like a toggle that is off."""
    chosen = _next_choice(view.watch, field)
    return with_value(view.watch, field.path, None if chosen == field.default else chosen)


def _choice_label(field: ChoiceField, view: WatchView) -> str:
    return f"{field.label} ({dict(field.options)[_next_choice(view.watch, field)]})"


def _toggle_rows(view: WatchView, group: str) -> list[list[Button]]:
    buttons = [(f"{'✅' if _is_on(view.watch, field) else '⬜'} {field.label}",
                watch_button(TOGGLE, view, field.code))
               for field in SOURCES[view.source].toggle_fields if field.group == group]
    if group == "filters":  # a choice button sits beside the toggles
        buttons += _choice_buttons(view, group)
    return [buttons[i:i + 2] for i in range(0, len(buttons), 2)]


def _choice_buttons(view: WatchView, group: str) -> list[Button]:
    return [(f"{field.label}: {dict(field.options)[_current_choice(view.watch, field)]}",
             watch_button(MATCH_CHOICE if group == "match" else CHOICE, view, field.code))
            for field in SOURCES[view.source].choice_fields if field.group == group]


def _chosen(watch: Mapping[str, Any], field: MultiField) -> set[str]:
    value = get_path(watch, field.path)
    return set(value) if isinstance(value, list) and value else set(field.default)


def _reread(ctx: AdminContext, view: WatchView) -> WatchView:
    watch = _by_name(ctx, view.source, view.name)
    return WatchView(view.source, watch) if watch is not None else view


def _multi_screen(view: WatchView, field: MultiField, note: str = "") -> Screen:
    chosen = _chosen(view.watch, field)
    rows = [[(f"{'✅' if value in chosen else '⬜'} {label}",
              watch_button(MULTI_FLIP, view, field.code, value))] for value, label in field.options]
    rows.append([("Default", watch_button(MULTI_DEFAULT, view, field.code))])
    rows.append(footer(CARD, view.source, view.token))
    shown = ", ".join(label for value, label in field.options if value in chosen)
    unset = get_path(view.watch, field.path) is None
    text = (f"{field.label} of {source_title(view.source)} Watch '{view.name}'\n"
            f"Now: {shown}{' (default)' if unset else ''}\nAt least one stays ticked.")
    return Screen((f"{note}\n\n" if note else "") + text, rows)


# ---- term lists ---------------------------------------------------------------------------------
LABEL_MAX = 40  # a long term is shortened on its button; the full text is on the screen


def _short(text: str) -> str:
    return text if len(text) <= LABEL_MAX else text[:LABEL_MAX - 1] + "…"


def _term_field(source: str, code: str) -> TermField:
    spec = SOURCES[source]
    return _by_code((*spec.term_fields, *(f for g in spec.term_groups for f in g.fields)), code)


def _term_group_of(source: str, code: str) -> TermGroup:
    return _by_code(SOURCES[source].term_groups, code)


def _terms_of(watch: Mapping[str, Any], field: TermField) -> list[str]:
    value = get_path(watch, field.path)
    return [str(term) for term in value] if isinstance(value, list) else []


def _terms_text(watch: Mapping[str, Any], field: TermField) -> str:
    return ", ".join(_terms_of(watch, field)) or UNSET


def _split_terms(reply: str) -> list[str]:
    """The terms of a reply: split on commas, `\\,` is a comma inside a term; stripped, no
    empty ones."""
    parts = (part.replace("\\,", ",").strip() for part in re.split(r"(?<!\\),", reply))
    return [part for part in parts if part]


def _terms_screen(view: WatchView, field: TermField, note: str = "") -> Screen:
    terms = _terms_of(view.watch, field)
    rows: list[list[Button]] = [
        [(f"❌ {_short(term)}",
          watch_button(TERM_DEL, view, field.code, str(index)))]
        for index, term in enumerate(terms)]
    rows.append([("Add", watch_button(TERM_ADD, view, field.code)),
                 *([("Clear all", watch_button(TERM_CLEAR, view, field.code))] if terms else [])])
    rows.append(footer(MATCH, view.source, view.token, view=view) if field.group == "match"
                else footer(TERM_GROUP, view.source, view.token, field.group, view=view))
    text = (f"{field.label} of {source_title(view.source)} Watch '{view.name}'\n"
            + (f"\n{_terms_text(view.watch, field)}" if terms else "\nNo terms.")
            + "\n\nPress ❌ to remove a term, Add to send more.")
    return Screen((f"{note}\n\n" if note else "") + text, rows)


def _save_terms(ctx: AdminContext, view: WatchView, field: TermField, terms: list[str],
                lead: str, *, cleared: bool = False) -> str:
    """Store the list (empty removes the key and its empty blocks); the note for the screen.
    A ConfigError (e.g. a term both included and excluded) leaves nothing saved."""
    new = with_value(view.watch, field.path, terms or None)
    saved = _save_changes(ctx, view, new, field.label, cleared=cleared)
    return f"{lead} {saved.note}" if lead and saved.changed else saved.note


@dataclass(frozen=True)
class Saved:
    note: str  # the sentence for the screen's or card's note
    changed: bool  # False: the Watch is as it was, nothing was stored


def _save(ctx: AdminContext, view: WatchView, new: Mapping[str, Any], label: str,
          *, cleared: bool = False) -> str:
    """Validate and store the changed Watch; the sentence for the card's note."""
    return _save_changes(ctx, view, new, label, cleared=cleared).note


def _save_changes(ctx: AdminContext, view: WatchView, new: Mapping[str, Any], label: str,
                  *, cleared: bool = False) -> Saved:
    """Validate and store the changed Watch (ConfigError: nothing saved), and say whether it
    changed at all."""
    if new == view.watch:
        return Saved(f"{label} is {'not set' if cleared else 'already that'}; nothing changed.",
                     False)
    fetch = save_watch(ctx, view.source, view.watch, new).reseeded
    note = (f"{', '.join(fetch)} changed; seeded again silently, nothing posted for what is "
            "online now." if fetch else f"{label} {'cleared' if cleared else 'changed'}.")
    if view.name in ctx.store.paused_names(view.source):
        verb = "Start" if awaits_start(ctx, view.source, view.name) else "Resume"
        note += f" It is paused: {verb} it for this to take effect."
    return Saved(note, True)


# ---- adding a Watch -----------------------------------------------------------------------------
def _check_name(ctx: AdminContext, source: str, name: str) -> None:
    """Let the Source's parser judge the name now (with placeholders for the fields that are asked
    for later), so a bad name is asked again at once, not after the last field. ConfigError."""
    spec = SOURCES[source]
    probe: dict[str, Any] = {"name": name}
    for field in spec.value_fields:
        if field.code in spec.new_fields:
            probe = with_value(probe, field.path, 1 if field.kind == "number" else "x")
    ctx.control.check_section(source, {spec.watch_key: [probe]})


def _ask_new(
    menu: Menu, ctx: AdminContext, source: str, card_id: int | None, name: str | None,
    todo: Sequence[ValueField], values: Mapping[str, str | int | float], error: str = "",
) -> None:
    """Ask for the next thing a new Watch needs: its name (`name` None), then the first of the
    `todo` fields; the reply goes on to the next, and the last one stores the Watch paused and
    opens its card. A reply that cannot be used gets `error` and the same prompt again."""
    title = source_title(source)
    if name is None:
        text = f"Send a name for the new {title} Watch; it must be unique in {title}."
    else:
        field = todo[0]
        text = f"Send the {field.label.lower()} for '{name}'." + (
            "\nA number." if field.kind == "number" else "")

    def on_reply(reply: AdminContext, answer: str) -> None:
        prompt = reply.prompt
        assert prompt is not None
        new_name, rest, got = name, todo, dict(values)
        try:
            if new_name is None:
                new_name = answer.strip()
                if not new_name:
                    raise Refused("A name cannot be empty.")
                if any(w["name"] == new_name for w in reply.store.watches(source)):
                    raise Refused(f"there is already a Watch '{new_name}' in {title}.")
                _check_name(reply, source, new_name)
            else:
                got[todo[0].code] = _parse_value(todo[0], answer)
                rest = todo[1:]
            if rest:
                reply.delete(prompt.message_id)
                reply.delete(reply.reply_id)
                _ask_new(menu, reply, source, prompt.card_id, new_name, rest, got)
                return
            watch: dict[str, Any] = {"name": new_name}
            for field in SOURCES[source].value_fields:
                if field.code in got:
                    watch = with_value(watch, field.path, got[field.code])
            lines = add_watch(reply, source, watch, paused=True)
        except (Refused, ConfigError) as exc:
            reply.delete(prompt.message_id)
            reply.delete(reply.reply_id)
            _ask_new(menu, reply, source, prompt.card_id, name, todo, values,
                     f"Not added: {exc}\n\n")
            return
        note = f"Added '{new_name}'. Paused until you start it."
        if lines:
            note += " Checked: " + "; ".join(lines) + "."
        menu.finish(reply, source, new_name, note,
                     prompt.message_id, prompt.card_id, reply.reply_id)

    ctx.ask(error + text, on_reply, card_id=card_id)


# ---- the Settings screen ------------------------------------------------------------------------
def _settings_spec(source: str) -> SourceSpec:
    spec = SOURCES.get(source)
    if spec is None or not spec.settings_fields:
        raise Refused(INVALID)
    return spec


def _setting_field(spec: SourceSpec, code: str) -> SettingField:
    return _by_code(spec.settings_fields, code)


def _num(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def _setting_now(field: SettingField, current: Any, stored: Mapping[str, Any] | None = None) -> str:
    """The value of the setting, or what an unset one means; `stored`: the Source's settings,
    for a setting that defaults to another one (`SettingField.as_key`)."""
    if current is None:
        if field.as_key is not None:
            other = (stored or {}).get(field.as_key)
            value = field.default() if other is None else other
            return f"{UNSET} (default: as {field.as_key}, {_num(value)} {field.unit})"
        return f"{UNSET} (default {_num(field.default())} {field.unit})"
    return f"{_num(current)} {field.unit}"


def settings_screen() -> Screen:
    """The Settings screen: a button per Source that has settings."""
    rows: list[list[Button]] = [[(spec.title, menu_button(SETTINGS_SOURCE, name))]
                                for name, spec in SOURCES.items() if spec.settings_fields]
    text = ("Settings of which Source? You change each setting by replying to a prompt; "
            "/settings <source> with a YAML block sets them all at once." if rows
            else "No Source has settings.")
    text += "\nThe Hearted chat is for all Sources."
    return Screen(text, [*rows, [("Hearted chat", menu_button(HEARTED))], footer(HOME)])


def hearted_screen(ctx: AdminContext, note: str = "") -> Screen:
    """The Hearted chat: what it is now, and a button for each Known chat that can be it (its
    check passed, and it has the delete right and allows ❤ and 💩). Known chats that cannot are
    listed with why; unset returns to Change notices as replies to the original Posts."""
    current = ctx.store.hearted_chat()
    shown = ctx.store.known_chat(current.chat_id) if current is not None else None
    lines = [f"Hearted chat: {chat_label(ctx.store, current.chat_id)}" if current is not None
             else "Hearted chat: not set (Change notices reply to the original Posts)."]
    lines.append("One chat for all Sources, where each Hearted item is copied and followed. "
                 "Choose a Known chat; keep it unmuted and mute the Watch chats instead.")
    rows: list[list[Button]] = []
    for known in ctx.store.known_chats():
        if not known.usable or known.gone:
            continue
        channel_id = known.check.channel_id
        if known.check.kind in GROUP_TYPES and channel_id is not None:
            # A discussion group stands for its channel: listed once, as the channel, which is
            # offered itself when it is a Known chat.
            if ctx.store.known_chat(channel_id) is None:
                rows.append([(f'Channel of "{known.title}"',
                              menu_button(HEARTED_SET, str(known.chat_id)))])
            continue
        reason = hearted_refusal(known)
        if reason is not None:
            lines.append(f'"{known.title}" can\'t be it yet: {reason}')
        elif current is None or current.chat_id != known.chat_id:
            rows.append([(known.title, menu_button(HEARTED_SET, str(known.chat_id)))])
    if shown is not None and not shown.hearted_usable:
        lines.append("It does not pass the checks any more; see its report in /chats.")
    if current is not None:
        rows.append([("Unset", menu_button(HEARTED_UNSET))])
    rows.append(footer(SETTINGS))
    return Screen((f"{note}\n\n" if note else "") + "\n".join(lines), rows)


def source_settings_screen(ctx: AdminContext, spec: SourceSpec, note: str = "") -> Screen:
    """One Source's settings: every setting with its value or default, each a button."""
    stored = source_settings(ctx, spec.name)
    lines = [f"{field.label}: {_setting_now(field, stored.get(field.key), stored)}"
             for field in spec.settings_fields]
    text = (f"{note}\n\n" if note else "") + f"{spec.title} settings:\n" + "\n".join(lines)
    rows: list[list[Button]] = [[(field.label, menu_button(SETTING, spec.name, field.code))]
                                for field in spec.settings_fields]
    return Screen(text, [*rows, footer(SETTINGS)])


def _finish_settings(
    ctx: AdminContext, spec: SourceSpec, note: str, *replaced: int | None
) -> None:
    """After an accepted answer: the Source's settings are sent fresh at the bottom with the
    note as the live Menu message, then the messages they replace (the prompt, the old screen,
    the reply) are deleted."""
    screen = source_settings_screen(ctx, spec, note)
    ctx.say(screen.text, buttons=screen.rows, screen=_screen_key(SETTINGS_SOURCE, [spec.name]),
            menu=True)
    for message_id in replaced:
        ctx.delete(message_id)


def _ask_setting(
    ctx: AdminContext, spec: SourceSpec, field: SettingField, text: str, card_id: int | None,
    error: str = "",
) -> None:
    def on_reply(reply: AdminContext, answer: str) -> None:
        prompt = reply.prompt
        assert prompt is not None
        try:
            new = {**source_settings(reply, spec.name), field.key: _parse_value(field, answer)}
            note = save_settings(reply, spec.name, new)
        except (Refused, ConfigError) as exc:
            reply.delete(prompt.message_id)
            reply.delete(reply.reply_id)
            _ask_setting(reply, spec, field, text, prompt.card_id, f"Not changed: {exc}\n\n")
            return
        _finish_settings(reply, spec, f"{field.label} changed; {note}",
                         prompt.message_id, prompt.card_id, reply.reply_id)

    clear = [("Clear", menu_button(SETTING_CLEAR, spec.name, field.code))]
    ctx.ask(error + text, on_reply, card_id=card_id, buttons=[clear])


# ---- location and radius ------------------------------------------------------------------------
OFFERS_KEPT = 20  # suggestion lists remembered at once; an older one is "expired"
MAX_PLACES = 8
PLACES_EXPIRED = "That list expired; press Location again."


def _location_spec(source: str) -> LocationField:
    location = SOURCES[source].location if source in SOURCES else None
    if location is None:
        raise Refused(INVALID)
    return location


def has_location(watch: Mapping[str, Any], field: LocationField) -> bool:
    return get_path(watch, (field.label_key,)) is not None or get_path(watch, (field.id_key,)) is not None


def _location_rows(view: WatchView) -> list[list[Button]]:
    field = SOURCES[view.source].location
    if field is None:
        return []
    row = [("Location", watch_button(LOCATION, view))]
    if has_location(view.watch, field):
        row.append(("Radius", watch_button(RADIUS, view)))
    return [row]


def _with_place(watch: Mapping[str, Any], field: LocationField, place: Place,
                radius: int | None) -> dict[str, Any]:
    new = with_value(watch, (field.label_key,), place.label)
    new = with_value(new, (field.id_key,), place.id)
    return with_value(new, (field.radius_key,), radius)


def _radius_rows(field: LocationField, callback: Callable[[int], str],
                 current: object = None) -> list[list[Button]]:
    buttons = [(f"{'✅ ' if km == current else ''}{km} km", callback(km)) for km in field.radii()]
    return [buttons[i:i + 4] for i in range(0, len(buttons), 4)]


def _ask_city(
    menu: Menu, ctx: AdminContext, view: WatchView, card_id: int | None, error: str = ""
) -> None:
    """Ask for a city; the reply is looked up and the suggestions are sent as buttons."""
    field = _location_spec(view.source)
    source, name = view.source, view.name
    now = get_path(view.watch, (field.label_key,))
    radius = get_path(view.watch, (field.radius_key,))
    text = (f"Send the city for '{name}'.\nNow: "
            + (f"{now}, {radius} km" if now is not None else "nationwide"))

    def on_reply(reply: AdminContext, answer: str) -> None:
        prompt = reply.prompt
        assert prompt is not None
        watch = _by_name(reply, source, name)
        if watch is None:
            reply.delete(prompt.message_id)
            _say_stale(reply)
            return
        current = WatchView(source, watch)
        try:
            places = reply.control.suggest_places(source, answer)[:MAX_PLACES]
        except ConfigError as exc:  # blocked or failed: nothing to choose from, nothing saved
            menu.finish(reply, source, name, f"Not changed: {exc}",
                         prompt.message_id, prompt.card_id, reply.reply_id)
            return
        reply.delete(prompt.message_id)
        if not places:
            reply.delete(reply.reply_id)
            _ask_city(menu, reply, current, prompt.card_id,
                      f"Not changed: no place found for '{answer}'.\n\n")
            return
        key = menu.remember_offer(places, prompt.card_id)
        rows: list[list[Button]] = [[(place.label, watch_button(LOCATION_PICK, current, key, str(i)))]
                                    for i, place in enumerate(places)]
        rows.append([("Type again", watch_button(LOCATION_AGAIN, current, key)),
                     ("Cancel", watch_button(CARD, current))])  # back to the card, in place
        reply.say(f"Which place for '{name}'?", buttons=rows,
                  screen=_screen_key(LOCATION_PICK, [source, watch_token(name)]), menu=True)
        reply.delete(reply.reply_id)

    ctx.ask(error + text, on_reply, card_id=card_id,
            buttons=[[("Nationwide", watch_button(LOCATION_NATIONWIDE, view))]])


def _finish_place(menu: Menu, ctx: AdminContext, view: WatchView, place: Place, radius: object,
                  card_id: int | None) -> None:
    """Store the chosen place with its radius; the card is sent fresh with the note, replacing the
    pressed message (the suggestions or radius buttons) and the old card."""
    field = _location_spec(view.source)
    assert isinstance(radius, int)
    note = _save(ctx, view, _with_place(view.watch, field, place, radius), "Location")
    menu.finish(ctx, view.source, view.name, f"Location is now {place.label}, {radius} km. {note}",
                 ctx.message_id, card_id)


# ---- categories ---------------------------------------------------------------------------------
INCLUDE, EXCLUDE = "i", "x"
TOP = 0  # the "category" whose children are the top level of the tree


def _category_spec(source: str) -> CategoryField:
    field = SOURCES[source].categories if source in SOURCES else None
    if field is None:
        raise Refused(INVALID)
    return field


def _category_path(field: CategoryField, kind: str) -> tuple[str, ...]:
    if kind not in (INCLUDE, EXCLUDE):
        raise Refused(INVALID)
    return field.include_path if kind == INCLUDE else field.exclude_path


def _category_ids(watch: Mapping[str, Any], path: Sequence[str]) -> list[int]:
    value = get_path(watch, path)
    return [i for i in value if isinstance(i, int)] if isinstance(value, list) else []


def _category_label(tree: Mapping[int, CategoryNode] | None, cid: int) -> str:
    node = tree.get(cid) if tree is not None else None
    return f"{node.name} ({cid})" if node is not None else str(cid)


def _categories_screen(menu: Menu, ctx: AdminContext, view: WatchView, note: str = "") -> Screen:
    field = _category_spec(view.source)
    lists = [(INCLUDE, "Include", _category_ids(view.watch, field.include_path)),
             (EXCLUDE, "Exclude", _category_ids(view.watch, field.exclude_path))]
    tree: dict[int, CategoryNode] | None = None
    if any(ids for _, _, ids in lists):  # names need the tree; without it the ids stand alone
        try:
            tree = menu.tree(ctx, view.source)
        except ConfigError as exc:
            note = f"{note}\n\nNames unavailable: {exc}".strip()
    rows: list[list[Button]] = [
        [(f"❌ {title}: {_short(_category_label(tree, cid))}",
          watch_button(CATS_DEL, view, kind, str(cid)))]
        for kind, title, ids in lists for cid in ids]
    rows.append([("Browse", watch_button(CATS_BROWSE, view, str(TOP))),
                 ("Add by id", watch_button(CATS_ADD, view))])
    if any(ids for _, _, ids in lists):
        rows.append([("Clear all", watch_button(CATS_CLEAR, view))])
    rows.append(footer(CARD, view.source, view.token))
    shown = "\n".join(
        f"{title}: {', '.join(_category_label(tree, cid) for cid in ids) or UNSET}"
        for _, title, ids in lists)
    text = (f"Categories of {source_title(view.source)} Watch '{view.name}'\n\n{shown}"
            "\n\nPress ❌ to remove one, Browse to pick from the tree.")
    return Screen((f"{note}\n\n" if note else "") + text, rows)


def _save_categories(ctx: AdminContext, view: WatchView, kind: str, ids: list[int],
                     lead: str) -> str:
    """Store one id list (empty removes the key and its empty blocks); the note for the screen.
    Unknown ids, an id both included and excluded, an exclude that leaves nothing: the check
    refuses, nothing is saved (`ConfigError`)."""
    path = _category_path(_category_spec(view.source), kind)
    saved = _save_changes(ctx, view, with_value(view.watch, path, ids or None), "Categories")
    return f"{lead} {saved.note}" if lead and saved.changed else saved.note


def _browse_screen(view: WatchView, tree: Mapping[int, CategoryNode], level: int) -> Screen:
    """A category of the tree: its subcategories as buttons, [Include] / [Exclude] for it."""
    field = _category_spec(view.source)
    included = _category_ids(view.watch, field.include_path)
    excluded = _category_ids(view.watch, field.exclude_path)

    def mark(cid: int) -> str:
        return "✅ " if cid in included else "🚫 " if cid in excluded else ""

    parent = None if level == TOP else level
    rows: list[list[Button]] = [
        [(f"{mark(node.id)}{_short(node.name)}", watch_button(CATS_BROWSE, view, str(node.id)))]
        for node in tree.values() if node.parent == parent]
    if level == TOP:
        back = footer(CATS, view.source, view.token, view=view)
        text = "Pick a category group."
    else:
        here = tree[level]
        rows.append([("Include", watch_button(CATS_SET, view, INCLUDE, str(level))),
                     ("Exclude", watch_button(CATS_SET, view, EXCLUDE, str(level)))])
        back = footer(CATS_BROWSE, view.source, view.token, str(here.parent or TOP), view=view)
        trail: list[str] = []
        node: CategoryNode | None = here
        while node is not None:
            trail.append(node.name)
            node = tree.get(node.parent) if node.parent is not None else None
        status = (" (included)" if level in included else " (excluded)" if level in excluded
                  else "")
        text = " ▸ ".join(reversed(trail)) + f" ({level}){status}" + (
            "" if len(rows) > 1 else "\nNo subcategories.")
    rows.append(back)
    return Screen(f"Categories of {source_title(view.source)} Watch '{view.name}'\n\n{text}", rows)


# ---- registering the screens --- -----------------------------------------------------------------
def register(d: Dispatcher) -> Menu:
    """Add the Menu's commands and buttons to the Dispatcher; returns the Menu for the
    commands that open one of its screens."""
    menu = Menu()
    d.callback(VERB)(menu.handle)

    d.on_expired = menu.open_home  # a reply to a prompt that is gone: Home with the sentence

    @menu.screen(HOME)
    def _home(ctx: AdminContext, args: Sequence[str]) -> Screen:
        return home_screen(ctx)

    @menu.screen(WATCHES)
    def _watches(ctx: AdminContext, args: Sequence[str]) -> Screen:
        return watches_screen(ctx, max(_number(args, 0), 0))

    @menu.screen(ADD)
    def _add(ctx: AdminContext, args: Sequence[str]) -> Screen:
        return Screen(
            "Add a Watch to which Source? You are asked for its name and what else it needs; "
            "it is stored paused until you start it. /add <source> with a YAML block adds a "
            "complete Watch at once.",
            [[(spec.title, menu_button(ADD_SOURCE, name)) for name, spec in SOURCES.items()],
             footer(HOME)])

    @menu.action(ADD_SOURCE)
    def _add_source(ctx: AdminContext, args: Sequence[str]) -> None:
        source = _arg(args, 0)
        if source not in SOURCES:
            raise Refused(INVALID)
        spec = SOURCES[source]
        todo = tuple(f for code in spec.new_fields for f in spec.value_fields if f.code == code)
        _ask_new(menu, ctx, source, ctx.message_id, None, todo, {})

    @menu.screen(SETTINGS)
    def _settings(ctx: AdminContext, args: Sequence[str]) -> Screen:
        return settings_screen()

    @menu.screen(HEARTED)
    def _hearted(ctx: AdminContext, args: Sequence[str]) -> Screen:
        return hearted_screen(ctx)

    @menu.action(HEARTED_SET)
    def _hearted_set(ctx: AdminContext, args: Sequence[str]) -> None:
        known = find_known(ctx.store, _arg(args, 0))
        if known is None:
            raise Refused("That chat is not known (any more).")
        target, reason = hearted_target(ctx, known)
        if reason is not None:  # the refusal is the note of the Hearted screen
            _show(ctx, hearted_screen(
                ctx, f'"{known.title}" can\'t be the Hearted chat: {reason}'))
            return
        copying = apply_hearted(ctx, target)
        _show(ctx, hearted_screen(ctx, f"{hearted_set_text(known, target)} {copying}"))

    @menu.action(HEARTED_UNSET)
    def _hearted_unset(ctx: AdminContext, args: Sequence[str]) -> None:
        text = apply_hearted(ctx, None)
        _show(ctx, hearted_screen(ctx, f"Hearted chat unset. {text}"))

    @menu.screen(SETTINGS_SOURCE)
    def _settings_source(ctx: AdminContext, args: Sequence[str]) -> Screen:
        return source_settings_screen(ctx, _settings_spec(_arg(args, 0)))

    @menu.action(SETTING)
    def _setting(ctx: AdminContext, args: Sequence[str]) -> None:
        spec = _settings_spec(_arg(args, 0))
        field = _setting_field(spec, _arg(args, 1))
        stored = source_settings(ctx, spec.name)
        text = (f"Send the new {field.label} for {spec.title}, a number"
                f" ({field.unit_word}).\nNow: {_setting_now(field, stored.get(field.key), stored)}")
        _ask_setting(ctx, spec, field, text, ctx.message_id)

    @menu.action(SETTING_CLEAR)
    def _setting_clear(ctx: AdminContext, args: Sequence[str]) -> None:
        spec = _settings_spec(_arg(args, 0))
        field = _setting_field(spec, _arg(args, 1))
        prompt = ctx.prompts.take(ctx.message_id) if ctx.message_id is not None else None
        current = dict(source_settings(ctx, spec.name))
        if field.key not in current:
            note = f"{field.label} is not set; nothing changed."
        else:
            del current[field.key]
            note = f"{field.label} cleared; " + save_settings(ctx, spec.name, current)
        _finish_settings(ctx, spec, note, ctx.message_id, prompt.card_id if prompt else None)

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
            [("Edit as YAML", watch_button(EDITYAML, view))],
            [("Remove", watch_button(REMOVE, view))],
            footer(CARD, view.source, token),
        ])

    @menu.watch_screen(EDITYAML)
    def _edit_yaml(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        return Screen(yaml_text(view.source, view.watch),
                      [footer(MORE, view.source, view.token, view=view)], html=True)

    @menu.watch_screen(REMOVE)
    def _remove(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        return Screen(remove_confirmation_text(ctx, view.source, view.watch), [
            [("Confirm remove", watch_button(REMOVE_GO, view))],
            footer(MORE, view.source, view.token, view=view)])

    @menu.watch_screen(REMOVE_GO)
    def _remove_go(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        note = forget_watch(ctx, view.source, view.watch)
        if note is None:  # it did not work; the Admin chat was told why
            raise Refused("Not removed: see the message below.")
        return Screen(note, [[("⬅ Watches", menu_button(WATCHES, "0")), HOME_BUTTON]])

    @menu.watch_screen(CHAT)
    def _chat(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        current = view.watch.get("chat_id")
        rows = [[(f"{'✅ ' if known.chat_id == current else ''}{known.title}",
                  watch_button(CHAT_SET, view, str(known.chat_id)))]
                for known in ctx.store.known_chats() if known.usable]
        rows.append([(f"{'✅ ' if current is None else ''}default",
                      watch_button(CHAT_SET, view, "default"))])
        rows.append(footer(CARD, view.source, view.token))
        now = (f"It posts to {chat_label(ctx.store, current)}." if current is not None
               else "It follows the default chat.")
        return Screen(f"Where should '{view.name}' post? {now} \"default\" removes its chat_id.",
                      rows)

    @menu.watch_action(CHAT_SET)
    def _chat_set(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> str:
        return move_watch_chat(ctx, view.source, view.watch, _arg(args, 0)).note

    @d.callback("source")
    def _source_switch(ctx: AdminContext, args: Sequence[str]) -> None:
        source, state = (list(args) + ["", ""])[:2]
        if source not in SOURCES or state not in ("on", "off"):
            ctx.answer(INVALID)
            return
        note = switch_source(ctx, source, state == "on")
        ctx.answer()
        ctx.screen = _screen_key(WATCHES, ["0"])
        _show(ctx, watches_screen(ctx, 0, note))

    def _match_screen(ctx: AdminContext, view: WatchView, note: str = "") -> Screen:
        spec = SOURCES[view.source]
        lines = [f"{field.label}: {field_value(view.watch, field)}"
                 for field in spec.card_fields if field.group == "match" and _shown(view.watch, field)]
        return Screen(
            (f"{note}\n\n" if note else "")
            + f"Match for {spec.title} Watch '{view.name}'\n\n" + "\n".join(lines),
            [*menu.screen_rows(MATCH, ctx, view), footer(CARD, view.source, view.token)])

    @menu.watch_screen(MATCH)
    def _match(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        return _match_screen(ctx, view)

    @menu.watch_screen(MATCH_CHOICE)
    def _match_choice(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        field = _choice_field(view.source, _arg(args, 0))
        note = _save(ctx, view, _chosen_choice(view, field), _choice_label(field, view))
        return _match_screen(ctx, _reread(ctx, view), note)

    @menu.screen_section(MATCH, order=10)
    def _match_values(ctx: AdminContext, view: WatchView) -> list[list[Button]]:
        return _value_rows(view, "match")

    @menu.screen_section(MATCH, order=20)
    def _match_choices(ctx: AdminContext, view: WatchView) -> list[list[Button]]:
        buttons = _choice_buttons(view, "match")
        return [buttons[i:i + 2] for i in range(0, len(buttons), 2)]

    @menu.card_section(order=30)
    def _delivery(ctx: AdminContext, view: WatchView) -> list[list[Button]]:
        rows = _toggle_rows(view, "delivery")
        chat = ("Chat", watch_button(CHAT, view))
        if rows and len(rows[-1]) < 3:  # the chat is where the posts go: in the Delivery row
            rows[-1].append(chat)
            return rows
        return [*rows, [chat]]

    @menu.watch_action(TOGGLE)
    def _toggle(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> str:
        field = _toggle_field(view.source, _arg(args, 0))
        on = not _is_on(view.watch, field)
        new = with_value(view.watch, field.path, True if on else None)  # off: the key is removed
        return _save(ctx, view, new, field.label)

    @menu.watch_action(CHOICE)
    def _choice(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> str:
        field = _choice_field(view.source, _arg(args, 0))
        return _save(ctx, view, _chosen_choice(view, field), _choice_label(field, view))

    @menu.watch_screen(MULTI)
    def _multi(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        return _multi_screen(view, _multi_field(view.source, _arg(args, 0)))

    @menu.watch_screen(MULTI_FLIP)
    def _multi_flip(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        field = _multi_field(view.source, _arg(args, 0))
        option = _arg(args, 1)
        chosen = _chosen(view.watch, field)
        if option not in dict(field.options):
            raise Refused(INVALID)
        if chosen == {option}:
            raise Refused(f"That is the last {field.label.lower()} kept: tick another first.")
        chosen ^= {option}
        ordered = [value for value, _ in field.options if value in chosen]
        note = _save(ctx, view, with_value(view.watch, field.path, ordered), field.label)
        return _multi_screen(_reread(ctx, view), field, note)

    @menu.watch_screen(MULTI_DEFAULT)
    def _multi_default(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        field = _multi_field(view.source, _arg(args, 0))
        note = _save(ctx, view, with_value(view.watch, field.path, None), field.label,
                     cleared=True)
        return _multi_screen(_reread(ctx, view), field, note)

    @menu.watch_screen(TERMS)
    def _terms(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        return _terms_screen(view, _term_field(view.source, _arg(args, 0)))

    @menu.watch_screen(TERM_DEL)
    def _term_del(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        field = _term_field(view.source, _arg(args, 0))
        terms = _terms_of(view.watch, field)
        index = _number(args, 1) if _arg(args, 1).isdigit() else len(terms)
        if index >= len(terms):  # the list changed since the screen was drawn
            return _terms_screen(view, field, "That term is already gone.")
        note = _save_terms(ctx, view, field, terms[:index] + terms[index + 1:],
                           f"Removed '{terms[index]}'.")
        return _terms_screen(_reread(ctx, view), field, note)

    @menu.watch_screen(TERM_CLEAR)
    def _term_clear(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        field = _term_field(view.source, _arg(args, 0))
        note = _save_terms(ctx, view, field, [], "", cleared=True)
        return _terms_screen(_reread(ctx, view), field, note)

    @menu.watch_prompt(TERM_ADD)
    def _term_add(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Ask:
        field = _term_field(view.source, _arg(args, 0))
        terms = _terms_of(view.watch, field)
        text = (f"Send the terms to add to {field.label.lower()} of '{view.name}', separated by "
                f"commas (write \\, for a comma inside a term).\n"
                f"Now: {', '.join(terms) if terms else UNSET}")

        def apply(ctx: AdminContext, view: WatchView, reply: str) -> Done:
            current = _terms_of(view.watch, field)
            known = {term.casefold() for term in current}
            added: list[str] = []
            parts = _split_terms(reply)
            for term in parts:
                if term.casefold() not in known:
                    known.add(term.casefold())
                    added.append(term)
            if not parts:
                raise Refused("Send at least one term.")
            if not added:
                note = f"{field.label}: nothing new, those terms are already in the list."
            else:
                note = _save_terms(ctx, view, field, current + added,
                                   f"Added {', '.join(f'{t!r}' for t in added)}.")
            return Done(note, screen=lambda fresh: _terms_screen(fresh, field, note),
                        screen_name=TERMS)
        return Ask(text, apply)

    @menu.watch_screen(TERM_GROUP)
    def _term_group(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        group = _term_group_of(view.source, _arg(args, 0))
        lines = [f"{f.short}: {_terms_text(view.watch, f)}" for f in group.fields]
        return Screen(
            f"{group.label} of {source_title(view.source)} Watch '{view.name}'\n\n"
            + "\n".join(lines),
            [[(f"{f.short} ▸", watch_button(TERMS, view, f.code)) for f in group.fields],
             footer(CARD, view.source, view.token)])

    @menu.screen_section(MATCH, order=5)
    def _match_terms(ctx: AdminContext, view: WatchView) -> list[list[Button]]:
        return [[(f"{f.short} ▸", watch_button(TERMS, view, f.code))
                 for f in SOURCES[view.source].term_fields]]

    @menu.card_section(order=11)
    def _location(ctx: AdminContext, view: WatchView) -> list[list[Button]]:
        return _location_rows(view)

    @menu.action(LOCATION)
    def _location_ask(ctx: AdminContext, args: Sequence[str]) -> None:
        view = menu.read(ctx, args)
        if view is None:
            _show_stale(ctx)
            return
        _location_spec(view.source)
        _ask_city(menu, ctx, view, ctx.message_id)

    @menu.prompt_action(LOCATION_NATIONWIDE)
    def _nationwide(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Done:
        field = _location_spec(view.source)
        new = view.watch
        for key in (field.label_key, field.id_key, field.radius_key):
            new = with_value(new, (key,), None)
        return Done(_save(ctx, view, new, "Location", cleared=True))

    @menu.action(LOCATION_AGAIN)
    def _location_again(ctx: AdminContext, args: Sequence[str]) -> None:
        view = menu.read(ctx, args)
        if view is None:
            _show_stale(ctx)
            return
        menu.take_offer(_arg(args, 2))
        # the suggestions turn back into the card, which asks again: Cancel then leaves a card
        ctx.screen = _screen_key(CARD, [view.source, view.token])
        _show(ctx, menu.card(ctx, view.source, view.name))
        _ask_city(menu, ctx, view, ctx.message_id)

    @menu.action(LOCATION_PICK)
    def _location_pick(ctx: AdminContext, args: Sequence[str]) -> None:
        view = menu.read(ctx, args)
        if view is None:
            _show_stale(ctx)
            return
        field = _location_spec(view.source)
        offered = menu.offer(_arg(args, 2))
        index = _number(args, 3)
        if offered is None or not 0 <= index < len(offered[0]):
            raise Refused(PLACES_EXPIRED)
        place = offered[0][index]
        radius = get_path(view.watch, (field.radius_key,))
        if radius is None:  # nationwide so far: the radius is still to be chosen
            rows = _radius_rows(field, lambda km: watch_button(
                LOCATION_RADIUS, view, args[2], args[3], str(km)))
            ctx.show(f"How far around {place.label} for '{view.name}'?",
                     [*rows, [("Cancel", watch_button(CARD, view))]])
            return
        _finish_place(menu, ctx, view, place, radius, offered[1])

    @menu.action(LOCATION_RADIUS)
    def _location_radius(ctx: AdminContext, args: Sequence[str]) -> None:
        view = menu.read(ctx, args)
        if view is None:
            _show_stale(ctx)
            return
        field = _location_spec(view.source)
        offered = menu.offer(_arg(args, 2))
        index = _number(args, 3)
        if offered is None or not 0 <= index < len(offered[0]):
            raise Refused(PLACES_EXPIRED)
        km = _number(args, 4)
        if km not in field.radii():
            raise Refused(INVALID)
        _finish_place(menu, ctx, view, offered[0][index], km, offered[1])

    @menu.watch_screen(RADIUS)
    def _radius(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        field = _location_spec(view.source)
        if not has_location(view.watch, field):
            raise Refused("Set a location first.")
        current = get_path(view.watch, (field.radius_key,))
        rows = _radius_rows(field, lambda km: watch_button(RADIUS_SET, view, str(km)), current)
        place = get_path(view.watch, (field.label_key,)) or "its place"
        return Screen(f"Radius around {place} for '{view.name}'\nNow: "
                      f"{f'{current} km' if current is not None else UNSET}",
                      [*rows, footer(CARD, view.source, view.token)])

    @menu.watch_action(RADIUS_SET)
    def _radius_set(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> str:
        field = _location_spec(view.source)
        km = _number(args, 0)
        if km not in field.radii():
            raise Refused(INVALID)
        return _save(ctx, view, with_value(view.watch, (field.radius_key,), km), "Radius")

    @menu.card_section(order=12)
    def _categories(ctx: AdminContext, view: WatchView) -> list[list[Button]]:
        return ([[("Categories ▸", watch_button(CATS, view))]]
                if SOURCES[view.source].categories is not None else [])

    @menu.watch_screen(CATS)
    def _cats(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        _category_spec(view.source)
        return _categories_screen(menu, ctx, view)

    @menu.watch_screen(CATS_BROWSE)
    def _cats_browse(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        _category_spec(view.source)
        tree = menu.tree(ctx, view.source)
        level = _number(args, 0)
        if level != TOP and level not in tree:
            raise Refused(INVALID)
        return _browse_screen(view, tree, level)

    @menu.watch_screen(CATS_SET)
    def _cats_set(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        field = _category_spec(view.source)
        kind = _arg(args, 0)
        path = _category_path(field, kind)
        tree = menu.tree(ctx, view.source)
        cid = _number(args, 1)
        if cid not in tree:
            raise Refused(INVALID)
        ids = _category_ids(view.watch, path)
        word = "Included" if kind == INCLUDE else "Excluded"
        label = _category_label(tree, cid)
        if cid in ids:
            return _categories_screen(menu, ctx, view, f"{label} is already there.")
        note = _save_categories(ctx, view, kind, [*ids, cid], f"{word} {label}.")
        return _categories_screen(menu, ctx, _reread(ctx, view), note)

    @menu.watch_screen(CATS_DEL)
    def _cats_del(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        field = _category_spec(view.source)
        kind = _arg(args, 0)
        ids = _category_ids(view.watch, _category_path(field, kind))
        cid = _number(args, 1)
        if cid not in ids:  # the list changed since the screen was drawn
            return _categories_screen(menu, ctx, view, "That category is already gone.")
        note = _save_categories(ctx, view, kind, [i for i in ids if i != cid],
                                f"Removed {cid}.")
        return _categories_screen(menu, ctx, _reread(ctx, view), note)

    @menu.watch_screen(CATS_CLEAR)
    def _cats_clear(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        field = _category_spec(view.source)
        new = with_value(with_value(view.watch, field.include_path, None),
                         field.exclude_path, None)
        note = _save(ctx, view, new, "Categories", cleared=True)
        return _categories_screen(menu, ctx, _reread(ctx, view), note)

    @menu.watch_prompt(CATS_ADD)
    def _cats_add(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Ask:
        field = _category_spec(view.source)
        now = _category_ids(view.watch, field.include_path)
        text = (f"Send the category ids to include for '{view.name}', separated by commas "
                f"(e.g. 217, 220).\nNow: {', '.join(map(str, now)) if now else UNSET}")

        def apply(ctx: AdminContext, view: WatchView, reply: str) -> Done:
            parts = [part.strip() for part in reply.split(",") if part.strip()]
            if not parts or not all(part.isdigit() for part in parts):
                raise Refused("Send category ids: numbers separated by commas.")
            current = _category_ids(view.watch, field.include_path)
            added = [i for i in dict.fromkeys(int(part) for part in parts) if i not in current]
            if not added:
                return Done("Categories: nothing new, those ids are already included.")
            return Done(_save_categories(ctx, view, INCLUDE, current + added,
                                         f"Included {', '.join(map(str, added))}."))
        return Ask(text, apply)

    @menu.card_section(order=10)
    def _search(ctx: AdminContext, view: WatchView) -> list[list[Button]]:
        return _value_rows(view, "search")

    @menu.card_section(order=20)
    def _filters(ctx: AdminContext, view: WatchView) -> list[list[Button]]:
        spec = SOURCES[view.source]
        multi = [(f"{field.label} ▸", watch_button(MULTI, view, field.code))
                 for field in spec.multi_fields if field.group == "filters"]
        groups = [(f"{group.label} ▸", watch_button(TERM_GROUP, view, group.code))
                  for group in spec.term_groups]
        return [[("Match ▸", watch_button(MATCH, view))], *_value_rows(view, "filters"),
                *([multi] if multi else []), *([groups] if groups else []),
                *_toggle_rows(view, "filters")]

    @menu.watch_prompt(VALUE)
    def _value(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Ask:
        field = _value_field(view.source, _arg(args, 0))
        current = get_path(view.watch, field.path)
        text = (f"Send the new {field.label.lower()} for '{view.name}'.\n"
                f"Now: {UNSET if current is None else current}"
                + ("\nA number." if field.kind == "number" else ""))
        clear = [] if field.required else [[("Clear", watch_button(VALUE_CLEAR, view, field.code))]]

        def apply(ctx: AdminContext, view: WatchView, reply: str) -> Done:
            new = with_value(view.watch, field.path, _parse_value(field, reply))
            return Done(_save(ctx, view, new, field.label))
        return Ask(text, apply, clear)

    @menu.prompt_action(VALUE_CLEAR)
    def _clear(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Done:
        field = _value_field(view.source, _arg(args, 0))
        if field.required:
            raise Refused(f"{field.label} cannot be cleared.")
        return Done(_save(ctx, view, with_value(view.watch, field.path, None), field.label,
                          cleared=True))

    @menu.watch_prompt(NAME)
    def _name(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Ask:
        def apply(ctx: AdminContext, view: WatchView, reply: str) -> Done:
            renamed = rename_watch(ctx, view.source, view.watch, reply)
            if not renamed.ok:
                raise Refused(renamed.reason or "the rename failed (the warning says why)")
            return Done(renamed.text, renamed.name)
        return Ask(f"Send the new name for '{view.name}'.", apply)

    @menu.watch_action("pause")
    def _pause(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> str:
        return set_paused(ctx, view.source, view.name, True)

    @menu.watch_action("resume")
    def _resume(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> str:
        return set_paused(ctx, view.source, view.name, False)

    @menu.watch_screen(START)
    def _start(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> Screen:
        if not awaits_start(ctx, view.source, view.name):
            raise Refused("It has run before: use Resume.")
        return Screen(
            f"Start {source_title(view.source)} Watch '{view.name}'? Its first run sees what is "
            "online now. Post current matches posts the matches among it; Start silently only "
            "records them, and only new items are posted after that.",
            [[("Post current matches", watch_button(START_GO, view, "post")),
              ("Start silently", watch_button(START_GO, view, "quiet"))],
             footer(CARD, view.source, view.token)])

    @menu.watch_action(START_GO)
    def _start_go(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> str:
        if view.name not in ctx.store.paused_names(view.source):
            return f"'{view.name}' is already running."
        if not awaits_start(ctx, view.source, view.name):
            return set_paused(ctx, view.source, view.name, False)  # it has run before
        return start_watch(ctx, view.source, view.watch, args[:1] == ["post"])

    @menu.watch_action("post")
    def _post(ctx: AdminContext, view: WatchView, args: Sequence[str]) -> str:
        return post_current(ctx, view.source, view.watch) or (
            f"'{view.name}' posts the matches that are online now and have no Post yet; the "
            "progress is in the message below.")

    @menu.card_section(order=100)
    def _actions(ctx: AdminContext, view: WatchView) -> list[list[Button]]:
        paused = view.name in ctx.store.paused_names(view.source)
        toggle = ("Resume", "resume") if paused else ("Pause", "pause")
        if paused and awaits_start(ctx, view.source, view.name):
            toggle = ("▶ Start", START)
        return [
            [(toggle[0], watch_button(toggle[1], view)),
             ("Post current matches", watch_button("post", view))],
            [("Name", watch_button(NAME, view)),
             ("More ▸", watch_button(MORE, view))],
        ]

    @d.command("menu", "open the menu: buttons for the Watches and their settings")
    def _menu_command(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None:
        menu.open(ctx, HOME)
        ctx.delete(message.get("message_id"))  # the command has done its job

    d.command("start", "")(_menu_command)  # what Telegram sends when a chat with the bot is opened
    return menu
