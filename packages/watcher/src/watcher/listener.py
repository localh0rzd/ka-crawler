"""The Orchestrator's one reader of Telegram updates.

Long-polls `getUpdates` (through the hub, so the lock and the one offset are shared). Hearts and
automatic forwards are recorded by the Poster and queued for their Source; messages and button
presses are handled here, in the Admin chat only.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from tgpost import TelegramError

from .adminchat import AdminContext, Dispatcher
from .hub import TelegramHub
from .setupcode import SetupCodes
from .source import SourceControl
from .watchstore import WatchStore

log = logging.getLogger(__name__)


def numeric_chat_id(value: int | str | None) -> int | None:
    """The number of a chat id as Telegram reports it in updates: a number, or a string of
    digits as a quoted YAML value gives (`"-100123"`). A `@name` has none."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip())
    return None


CLAIMABLE_CHATS = frozenset({"private", "group", "supergroup"})  # not "channel"


class AdminListener:
    """`admin_chat_id` None (or a `@name`, which updates cannot be matched against): only
    hearts are read and `/claim` is listened for; every other message is ignored. Updates are
    read from every chat, so a chat can claim the Admin chat with a Setup code (`codes`); the
    listener then serves that chat at once. `sleep` must return early on stop."""

    def __init__(
        self,
        hub: TelegramHub,
        db_path: Path,
        admin_chat_id: int | str | None,
        dispatcher: Dispatcher,
        stop: threading.Event,
        sleep: Callable[[float], None],
        *,
        poll_timeout: int,
        gap: float,
        error_pause: float,
        control: SourceControl,
        codes: SetupCodes | None = None,
    ) -> None:
        self._control = control
        self._codes = codes if codes is not None else SetupCodes()
        self._hub, self._db_path, self._dispatcher = hub, db_path, dispatcher
        self._stop, self._sleep = stop, sleep
        self._poll_timeout, self._gap, self._error_pause = poll_timeout, gap, error_pause
        self._admin = numeric_chat_id(admin_chat_id)
        if admin_chat_id is not None and self._admin is None:
            log.warning(
                "admin_chat_id %r is a channel name, not a number: Telegram updates carry only "
                "the number of a chat, so commands in the Admin chat are DISABLED (warnings are "
                "still sent). Use the numeric id (e.g. -1001234567890).", admin_chat_id,
            )

    def run(self) -> None:
        store = WatchStore(self._db_path)  # a connection of this thread
        try:
            while not self._stop.is_set():
                try:
                    self._hub.poll_updates(self._poll_timeout)
                    for update in self._hub.take_updates():
                        self._handle(store, update)
                except (TelegramError, sqlite3.Error) as exc:
                    log.warning("reading Telegram updates failed: %s", exc)
                    self._sleep(self._error_pause)
                except Exception:  # noqa: BLE001 - the listener must outlive any one update
                    log.exception("the Admin chat listener hit an error")
                    self._sleep(self._error_pause)
                self._sleep(self._gap)
        finally:
            store.close()

    def _handle(self, store: WatchStore, update: Mapping[str, Any]) -> None:
        query = update.get("callback_query")
        message = query["message"] if query else update.get("message")
        chat_id = (message or {}).get("chat", {}).get("id")
        if self._admin is None or chat_id != self._admin:
            if message is not None and not query:
                self._try_claim(store, message)
            else:
                log.debug("ignored an update from chat %s (not the Admin chat)", chat_id)
            return
        ctx = AdminContext(
            self._admin, store, self._hub, self._control,
            callback_id=query["id"] if query else None,
        )
        try:
            if query:
                self._dispatcher.handle_callback(ctx, str(query.get("data") or ""))
            else:
                assert message is not None
                self._dispatcher.handle_message(ctx, message)
        except TelegramError as exc:
            log.warning("could not answer in the Admin chat: %s", exc)
        except Exception:  # noqa: BLE001 - a bug in one command must not end the listener
            log.exception("Admin chat command failed")
            self._try(lambda: ctx.say("Sorry, that failed. The log has the details."))
        finally:
            self._try(ctx.answer)  # the button stops spinning whatever happened

    def _try_claim(self, store: WatchStore, message: Mapping[str, Any]) -> None:
        """`/claim <code>` (or `/claim@<bot> <code>`) from a private chat or group makes it the
        Admin chat if the code is valid. Anything else, a wrong code too, gets no reply."""
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        code = self._claim_code(message)
        if code is None or not isinstance(chat_id, int) or isinstance(chat_id, bool):
            log.debug("ignored an update from chat %s (not the Admin chat)", chat_id)
            return
        if chat.get("type") not in CLAIMABLE_CHATS:
            log.info("chat %s is a %s: only a private chat or a group can be the Admin chat",
                     chat_id, chat.get("type"))
            return
        if not self._codes.redeem(code, chat_id):
            log.info("a /claim from chat %s was refused (wrong or expired code)", chat_id)
            return
        store.set_chat_setting("admin_chat_id", chat_id)
        self._admin = chat_id
        log.warning("chat %s (%s) is now the Admin chat", chat_id, chat.get("title") or chat.get("first_name") or "?")
        self._control.chats_changed()
        welcome = ("This chat is now the Admin chat: warnings arrive here and Watches are "
                   "managed from here. Anyone in this chat may change them.\n\n"
                   + "\n".join(self._dispatcher.help_lines()))
        self._try(lambda: self._hub.send_message(chat_id, welcome))

    def _claim_code(self, message: Mapping[str, Any]) -> str | None:
        """The code of a `/claim` message for this bot, else None."""
        text = str(message.get("text") or "")
        word, _, rest = text.strip().partition(" ")
        command, _, addressee = word.partition("@")
        if command != "/claim" or not rest.strip():
            return None
        if addressee and addressee.lower() != self._hub.bot_username().lower():
            return None  # for another bot in the same group
        return rest.strip()

    @staticmethod
    def _try(action: Callable[[], None]) -> None:
        try:
            action()
        except TelegramError as exc:
            log.warning("could not answer in the Admin chat: %s", exc)
