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


class AdminListener:
    """`admin_chat_id` None (or a `@name`, which updates cannot be matched against): only
    hearts are read, every message is ignored. `sleep` must return early on stop."""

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
    ) -> None:
        self._control = control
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

    @staticmethod
    def _try(action: Callable[[], None]) -> None:
        try:
            action()
        except TelegramError as exc:
            log.warning("could not answer in the Admin chat: %s", exc)
