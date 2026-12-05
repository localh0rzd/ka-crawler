"""The Admin chat's command dispatcher: what a message or a button press in the Admin chat
turns into.

Extending it: register a handler on a `Dispatcher` (see `commands.py`).

    @dispatcher.command("name", "one line for /help")
    def _(ctx: AdminContext, args: str, message: Mapping[str, Any]) -> None: ...

    @dispatcher.callback("verb")
    def _(ctx: AdminContext, args: Sequence[str]) -> None: ...

A command's `args` is everything after the command word, newlines included (a YAML block);
`message` is the raw Telegram message (an attached `document` is in there). A button carries
`callback_data` built with `encode_callback(verb, *args)`: Telegram allows 64 bytes, so a Watch
is referred to by `watch_token(name)` (10 hex digits) next to its Source name, and looked up
again with `find_watch` when the button is pressed. Handlers run in the listener thread, after
the update was recorded, and may call Telegram through the context.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import yaml

from .hub import TelegramHub
from .source import SourceControl
from .sources import SOURCES
from .watchstore import WatchStore

log = logging.getLogger(__name__)

MAX_CALLBACK_DATA = 64  # bytes, Telegram's limit for an inline button's callback_data

Button = tuple[str, str]  # (label, callback_data)


def encode_callback(verb: str, *args: str) -> str:
    data = ":".join((verb, *args))
    if len(data.encode()) > MAX_CALLBACK_DATA:
        raise ValueError(f"callback data {data!r} is longer than {MAX_CALLBACK_DATA} bytes")
    return data


def watch_token(name: str) -> str:
    """A short, stable stand-in for a Watch name in `callback_data`."""
    return hashlib.blake2s(name.encode(), digest_size=5).hexdigest()


def find_watch(
    sections: Mapping[str, Mapping[str, Any]], source: str, token: str
) -> Mapping[str, Any] | None:
    """The raw Watch of `source` whose name has this token, if it still exists."""
    spec = SOURCES.get(source)
    if spec is None:
        return None
    for watch in sections.get(source, {}).get(spec.watch_key, []):
        if watch_token(watch["name"]) == token:
            return watch  # type: ignore[no-any-return]
    return None


def watch_yaml(watch: Mapping[str, Any]) -> str:
    """A Watch in exactly the format of one entry of the config's `searches:` / `watches:`."""
    return yaml.safe_dump(dict(watch), sort_keys=False, allow_unicode=True)


def keyboard(rows: Sequence[Sequence[Button]]) -> dict[str, Any]:
    return {"inline_keyboard": [
        [{"text": label, "callback_data": data} for label, data in row] for row in rows
    ]}


@dataclass
class AdminContext:
    """What a handler may do: read and write the Watches, tell the Orchestrator about it
    (`control.changed(source, *changes)` after every write that a running Source must notice),
    and answer in the Admin chat."""

    chat_id: int
    store: WatchStore
    hub: TelegramHub
    control: SourceControl  # tell the Orchestrator what a change to the store means
    lookup: Callable[[int | str], Mapping[str, Any]] | None = None  # getChat of an id or `@name`
    callback_id: str | None = None  # set when a button was pressed
    message_id: int | None = None  # the message that button is on (to edit it in place)
    answered: bool = field(default=False, init=False)

    def say(
        self, text: str, *, html_text: bool = False, buttons: Sequence[Sequence[Button]] = ()
    ) -> None:
        """Send one message. `html_text`: `text` is Telegram HTML (escape with `html.escape`)."""
        self.hub.send_message(
            self.chat_id, text, parse_mode="HTML" if html_text else None,
            reply_markup=keyboard(buttons) if buttons else None,
        )

    def show(self, text: str, buttons: Sequence[Sequence[Button]] = ()) -> None:
        """Show a Menu screen: edit the message of the pressed button in place (a new message
        when there is none, or it is gone)."""
        if self.message_id is not None and self.hub.edit_message_text(
                self.chat_id, self.message_id, text, reply_markup=keyboard(buttons)):
            return
        self.say(text, buttons=buttons)

    def send_file(self, filename: str, content: bytes, caption: str | None = None) -> None:
        self.hub.send_document(self.chat_id, filename, content, caption)

    def answer(self, text: str | None = None) -> None:
        """Answer the pressed button (stops its spinner; `text` shows as a short toast). Done
        automatically after the handler if it did not."""
        if self.callback_id is not None and not self.answered:
            self.answered = True
            self.hub.answer_callback(self.callback_id, text)


CommandHandler = Callable[[AdminContext, str, Mapping[str, Any]], None]
CallbackHandler = Callable[[AdminContext, Sequence[str]], None]


class Dispatcher:
    def __init__(self) -> None:
        self._commands: dict[str, tuple[CommandHandler, str]] = {}
        self._callbacks: dict[str, CallbackHandler] = {}
        self.command_order: list[str] = []  # the commands Telegram's command menu lists

    def command(
        self, name: str, help_text: str
    ) -> Callable[[CommandHandler], CommandHandler]:
        def register(handler: CommandHandler) -> CommandHandler:
            self._commands[name] = (handler, help_text)
            return handler
        return register

    def callback(self, verb: str) -> Callable[[CallbackHandler], CallbackHandler]:
        def register(handler: CallbackHandler) -> CallbackHandler:
            self._callbacks[verb] = handler
            return handler
        return register

    def telegram_commands(self) -> list[tuple[str, str]]:
        """(name, description) of the commands in `command_order` that have a help text: what
        Telegram's command menu shows in the Admin chat."""
        return [(name, self._commands[name][1][:256]) for name in self.command_order
                if name in self._commands and self._commands[name][1]]

    def help_lines(self) -> list[str]:
        return [f"/{name}: {text}" for name, (_, text) in self._commands.items() if text]

    def handle_message(self, ctx: AdminContext, message: Mapping[str, Any]) -> None:
        text = str(message.get("text") or message.get("caption") or "")
        if not text.startswith("/"):
            return  # ordinary talk in the chat is not for the bot
        head, _, args = text.partition("\n")
        word, _, rest = head.partition(" ")
        name = word[1:].partition("@")[0]  # "/list@my_bot" -> "list"
        args = (rest + ("\n" + args if args else "")).strip()
        entry = self._commands.get(name)
        if entry is None:
            ctx.say(f"Unknown command /{name}. /help lists the commands.")
            return
        entry[0](ctx, args, message)

    def handle_callback(self, ctx: AdminContext, data: str) -> None:
        verb, *args = data.split(":")
        handler = self._callbacks.get(verb)
        if handler is None:
            ctx.say("This button is no longer valid.")
            return
        handler(ctx, args)
