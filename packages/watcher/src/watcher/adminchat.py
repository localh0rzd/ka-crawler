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

A handler that needs free text from the user asks with `ctx.ask(text, on_reply)`: the bot sends
the prompt (with a [Cancel] button) and remembers it; the user's reply to it (or, in a private
Admin chat, their next plain message) calls `on_reply(ctx, text)` with a context whose `prompt`
is the Prompt and `reply_id` the user's message. See `prompts.py` and `menu.py`.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import yaml
from tgpost import ChatCheck

from .hub import TelegramHub
from .prompts import Prompt, Prompts
from .source import SourceControl
from .sources import SOURCES
from .watchstore import WatchStore

log = logging.getLogger(__name__)

MAX_CALLBACK_DATA = 64  # bytes, Telegram's limit for an inline button's callback_data

Button = tuple[str, str]  # (label, callback_data)
EXPIRED = "That prompt expired; open the field again from /menu."
PROMPT_CANCEL = "pcancel"  # the [Cancel] button of a prompt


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
    # A fresh check of a chat (id, kind and title to use when it cannot run): see ChatReporter.check_chat
    check: Callable[[int, str, str], ChatCheck] | None = None
    callback_id: str | None = None  # set when a button was pressed
    message_id: int | None = None  # the message that button is on (to edit it in place)
    prompts: Prompts = field(default_factory=Prompts)  # the Dispatcher's pending prompts
    prompt: Prompt | None = None  # set while a reply is being handled: the prompt it answers
    reply_id: int | None = None  # the user's reply message, while one is being handled
    screen: str | None = None  # the Menu screen this press or command shows (see `show`)
    answered: bool = field(default=False, init=False)

    def say(
        self, text: str, *, html_text: bool = False, buttons: Sequence[Sequence[Button]] = (),
        screen: str | None = None
    ) -> int | None:
        """Send one message (its id). `html_text`: `text` is Telegram HTML (escape with
        `html.escape`); `screen` names the Menu screen it shows, for prompts asked from it."""
        message_id = self.hub.send_message(
            self.chat_id, text, parse_mode="HTML" if html_text else None,
            reply_markup=keyboard(buttons) if buttons else None,
        )
        if message_id is not None and screen is not None:
            self.prompts.shown(message_id, screen)
        return message_id

    def show(self, text: str, buttons: Sequence[Sequence[Button]] = ()) -> None:
        """Show a Menu screen: edit the message of the pressed button in place (a new message
        when there is none, or it is gone).

        This is the one place that notices the user leaving a Menu screen: a prompt asked from
        a message that now shows another `self.screen` is deleted, and a new Menu message (a
        command) deletes every pending prompt, so no stale question waits for an answer."""
        if self.message_id is not None and self.hub.edit_message_text(
                self.chat_id, self.message_id, text, reply_markup=keyboard(buttons)):
            self._delete_prompts(self.prompts.shown(self.message_id, self.screen))
            return
        self.cancel_prompts()
        self.say(text, buttons=buttons, screen=self.screen)

    def _delete_prompts(self, gone: Sequence[Prompt]) -> None:
        for prompt in gone:
            self.delete(prompt.message_id)

    def ask(
        self, text: str, on_reply: Callable[[AdminContext, str], None], *,
        card_id: int | None = None, buttons: Sequence[Sequence[Button]] = ()
    ) -> None:
        """Send a prompt and remember it: the user's reply to it calls `on_reply(ctx, text)`.
        `buttons` come above [Cancel]; `card_id` (the pressed message by default) is the Menu
        message that is replaced when the prompt is answered; a card has one prompt at a time,
        so asking again from it deletes the older one."""
        card = card_id if card_id is not None else self.message_id
        if card is not None:
            self._delete_prompts(self.prompts.drop_card(card))
        rows = [*buttons, [("Cancel", encode_callback(PROMPT_CANCEL))]]
        message_id = self.hub.send_message(self.chat_id, text, reply_markup=keyboard(rows))
        if message_id is not None:
            self.prompts.add(message_id, on_reply, card)

    def delete(self, message_id: int | None) -> None:
        """Delete a message of the Admin chat, best effort."""
        if message_id is not None:
            self.hub.delete_message(self.chat_id, message_id)
            for prompt in self.prompts.drop_card(message_id):  # its prompts have no card left
                self.hub.delete_message(self.chat_id, prompt.message_id)

    def cancel_prompts(self) -> int:
        """Drop every pending prompt (and delete the prompt messages); how many there were."""
        gone = self.prompts.clear()
        for prompt in gone:
            self.delete(prompt.message_id)
        return len(gone)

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
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._commands: dict[str, tuple[CommandHandler, str]] = {}
        self._callbacks: dict[str, CallbackHandler] = {PROMPT_CANCEL: self._cancel_prompt}
        self.prompts = Prompts(clock)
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

    def _cancel_prompt(self, ctx: AdminContext, args: Sequence[str]) -> None:
        if ctx.message_id is not None:
            self.prompts.take(ctx.message_id)
            ctx.delete(ctx.message_id)
        ctx.answer("Cancelled.")

    def _answered(self, message: Mapping[str, Any]) -> Prompt | None:
        """The pending prompt this message answers, without taking it: a reply to the prompt, or
        in a private chat a plain message (it answers the newest one)."""
        text = str(message.get("text") or "")
        if not text or text.startswith("/"):
            return None
        replied = (message.get("reply_to_message") or {}).get("message_id")
        if isinstance(replied, int):
            return next((p for p in self.prompts.pending() if p.message_id == replied), None)
        if (message.get("chat") or {}).get("type") == "private":
            return self.prompts.newest()
        return None

    def expects_reply(self, message: Mapping[str, Any]) -> bool:
        """True when `handle_message` takes this message as the answer to a prompt."""
        return self._answered(message) is not None

    def handle_message(self, ctx: AdminContext, message: Mapping[str, Any]) -> None:
        text = str(message.get("text") or message.get("caption") or "")
        answered = self._answered(message)
        if answered is not None:
            self.prompts.take(answered.message_id)
            ctx.prompt, ctx.reply_id = answered, message.get("message_id")
            answered.on_reply(ctx, text.strip())
            return
        replied = message.get("reply_to_message") or {}
        if (replied.get("from") or {}).get("is_bot") and text and not text.startswith("/"):
            ctx.say(EXPIRED)  # a reply to one of the bot's messages, but not to a pending prompt
            return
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
