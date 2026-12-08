"""The Orchestrator's one reader of Telegram updates.

Long-polls `getUpdates` (through the hub, so the lock and the one offset are shared). Hearts and
automatic forwards are recorded by the Poster and queued for their Source; messages and button
presses are handled here, in the Admin chat only.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from tgpost import TelegramError, chat_name

from .adminchat import AdminContext, Dispatcher
from .chatreport import ChatReporter, pasted_chat
from .hub import TelegramHub
from .setupcode import SetupCodes
from .source import SourceControl
from .watchstore import WatchStore, numeric_chat_id

log = logging.getLogger(__name__)


CLAIMABLE_CHATS = frozenset({"private", "group", "supergroup"})  # not "channel"
NEUTRAL_REPLY = ("If you run this bot, the setup code is in its log. "
                 "Send /claim <code> here.")


def register_commands(
    hub: TelegramHub, dispatcher: Dispatcher, chat_id: int, old: int | str | None = None
) -> None:
    """Telegram's command menu: the Admin chat sees the admin commands, no other chat does.
    `old`, the Admin chat it moved from, loses its list. Best effort."""
    try:
        hub.set_my_commands(chat_id, dispatcher.telegram_commands())
        if old is not None and old != chat_id:
            hub.delete_my_commands(old)
    except TelegramError as exc:
        log.warning("could not register the command list with Telegram: %s", exc)


class AdminListener:
    """`admin_chat_id` None (or a `@name`, which updates cannot be matched against): only
    hearts are read and `/claim` is listened for; every other message is ignored. Updates are
    read from every chat. A chat that is not the Admin chat gets a Setup code bound to it in
    the log when it writes (a group only when it sends a bot command; once per code a neutral reply), and can claim the Admin chat with
    it (`codes`), also while one exists: the listener then serves the new chat at once and the
    old one is told. `sleep` must return early on stop."""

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
        reporter: ChatReporter | None = None,
    ) -> None:
        self._control = control
        self._reporter = reporter
        self._codes = codes if codes is not None else SetupCodes()
        self._hub, self._db_path, self._dispatcher = hub, db_path, dispatcher
        self._stop, self._sleep = stop, sleep
        self._poll_timeout, self._gap, self._error_pause = poll_timeout, gap, error_pause
        self._admin = numeric_chat_id(admin_chat_id)
        self._admin_target = admin_chat_id  # who hears of a move (a `@name` too)
        if admin_chat_id is not None and self._admin is None:
            log.warning(
                "admin_chat_id %r is a channel name, not a number: Telegram updates carry only "
                "the number of a chat, so commands in the Admin chat are DISABLED (warnings are "
                "still sent). Use the numeric id (e.g. -1001234567890).", admin_chat_id,
            )

    def run(self) -> None:
        store = WatchStore(self._db_path)  # a connection of this thread
        try:
            if self._admin is not None:
                self._recheck_stale(store, self._admin)
                self._report_in_use(store, self._admin)
                self._repair_hearted(store, self._admin)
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
        member = update.get("my_chat_member")
        if member is not None:
            self._member_changed(store, member)
            return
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
            lookup=self._reporter.lookup if self._reporter is not None else None,
            check=self._reporter.check_chat if self._reporter is not None else None,
            callback_id=query["id"] if query else None,
            message_id=query["message"].get("message_id") if query else None,
            prompts=self._dispatcher.prompts,
        )
        try:
            if query:
                self._dispatcher.handle_callback(ctx, str(query.get("data") or ""))
            else:
                assert message is not None
                pasted = (pasted_chat(message) if self._reporter is not None
                          and not self._dispatcher.expects_reply(message) else None)
                if pasted is not None and self._reporter is not None:
                    self._reporter.report_pasted(store, self._admin, pasted)
                else:
                    self._dispatcher.handle_message(ctx, message)
        except TelegramError as exc:
            log.warning("could not answer in the Admin chat: %s", exc)
        except Exception:  # noqa: BLE001 - a bug in one command must not end the listener
            log.exception("Admin chat command failed")
            self._try(lambda: ctx.say("Sorry, that failed. The log has the details."))
        finally:
            self._try(ctx.answer)  # the button stops spinning whatever happened

    def _member_changed(self, store: WatchStore, member: Mapping[str, Any]) -> None:
        """The bot's own status in a chat changed: report it to the Admin chat."""
        if self._reporter is None:
            return
        try:
            self._reporter.on_my_chat_member(store, self._admin, member)
        except TelegramError as exc:
            log.warning("could not report a chat to the Admin chat: %s", exc)
        except Exception:  # noqa: BLE001 - a bug in one report must not end the listener
            log.exception("reporting a chat to the Admin chat failed")

    def _try_claim(self, store: WatchStore, message: Mapping[str, Any]) -> None:
        """A message from a chat that is not the Admin chat. `/claim <code>` (or
        `/claim@<bot> <code>`) from a private chat or group makes it the Admin chat if the code
        is valid; a wrong code gets no reply. Any other message from a private chat, and a bot
        command (a text starting with `/`) from a group, asks for access: a Setup code bound to
        that chat is logged and the chat gets one neutral reply. Other group talk is ignored."""
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        if not isinstance(chat_id, int) or isinstance(chat_id, bool):
            log.debug("ignored an update from chat %s (not the Admin chat)", chat_id)
            return
        if chat.get("type") not in CLAIMABLE_CHATS:
            log.info("chat %s is a %s: only a private chat or a group can be the Admin chat",
                     chat_id, chat.get("type"))
            return
        code = self._claim_code(message)
        if code is None:
            if chat.get("type") == "private" or str(message.get("text") or "").startswith("/"):
                self._request_access(chat_id, chat_name(chat))
            else:  # talk in a group the bot happens to be in
                log.debug("ignored a message from group %s (not a command)", chat_id)
        elif self._codes.redeem(code, chat_id):
            self._claimed(store, chat_id, chat_name(chat))
        else:
            log.info("a /claim from chat %s was refused (wrong or expired code)", chat_id)

    def _request_access(self, chat_id: int, name: str) -> None:
        code = self._codes.issue_for(chat_id)
        if code is None:
            log.debug("chat %s asked for access: rate limit, no code issued", chat_id)
            return
        log.warning(
            'Setup: chat "%s" (id %s) asked for access. Send /claim %s there to make it the '
            "Admin chat.", name, chat_id, code)
        self._try(lambda: self._hub.send_message(chat_id, NEUTRAL_REPLY))

    def _claimed(self, store: WatchStore, chat_id: int, name: str) -> None:
        old = self._admin_target
        store.set_chat_setting("admin_chat_id", chat_id)
        self._admin = self._admin_target = chat_id
        log.warning("chat %s (%s) is now the Admin chat", chat_id, name)
        self._control.chats_changed()
        register_commands(self._hub, self._dispatcher, chat_id, old)
        if old is not None and old != chat_id:  # best effort: the move stands either way
            self._try(lambda: self._hub.send_message(old, f"The Admin chat moved to {name}."))
        welcome = ("This chat is now the Admin chat: warnings arrive here and Watches are "
                   "managed from here. Anyone in this chat may change them.\n\n"
                   + "\n".join(self._dispatcher.help_lines()))
        self._try(lambda: self._hub.send_message(chat_id, welcome))
        if self._reporter is not None:  # chats the bot was added to before this claim
            try:
                self._reporter.report_unreported(store, chat_id)
            except TelegramError as exc:
                log.warning("could not report the Known chats to the new Admin chat: %s", exc)
            self._report_in_use(store, chat_id)
            self._repair_hearted(store, chat_id)

    def _recheck_stale(self, store: WatchStore, admin: int) -> None:
        """Known chats checked by an older version of the bot are checked again."""
        if self._reporter is None:
            return
        try:
            self._reporter.recheck_stale(store, admin)
        except (TelegramError, sqlite3.Error) as exc:
            log.warning("could not check the Known chats again: %s", exc)

    def _report_in_use(self, store: WatchStore, admin: int) -> None:
        """Chats in use that the bot never learned of from Telegram become Known chats."""
        if self._reporter is None:
            return
        try:
            self._reporter.report_in_use(store, admin)
        except (TelegramError, sqlite3.Error) as exc:
            log.warning("could not report the chats in use to the Admin chat: %s", exc)

    def _repair_hearted(self, store: WatchStore, admin: int) -> None:
        """A Hearted chat that is a channel's discussion group becomes the channel."""
        if self._reporter is None:
            return
        try:
            self._reporter.repair_hearted(store, admin, self._control)
        except (TelegramError, sqlite3.Error) as exc:
            log.warning("could not check the Hearted chat against its channel: %s", exc)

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
    def _try(action: Callable[[], object]) -> None:
        try:
            action()
        except TelegramError as exc:
            log.warning("could not answer in the Admin chat: %s", exc)
