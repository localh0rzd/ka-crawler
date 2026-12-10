"""Sends, edits and deletes the Telegram messages of Posts (Bot API over httpx)."""

from __future__ import annotations

import json
import logging
import tempfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

import httpx

from .post import (
    ALBUM_LIMIT,
    entities,
    has_markers,
    MESSAGE_LIMIT,
    Post,
    PostKey,
    SendProgress,
    SentMessage,
    album_caption,
    cut_utf16,
    header_text,
    marked_caption,
    plain,
    split_text,
)
from .store import PostStore, is_copy_watch
from .telegram import (
    API,
    ChatLookupError,
    DiscussionAccessError,
    ForwardNotFound,
    TelegramError,
    send_with_retries,
)

log = logging.getLogger(__name__)

DELETE_BATCH = 100  # most message ids one deleteMessages call takes
TELEGRAM_MIN_GAP_S = 2.0  # min pause between the end of one Telegram send and the next start
FORWARD_POLL_TIMEOUT_S = 5  # long-poll length of one getUpdates call while waiting for a forward
FORWARD_WAIT_S = 60.0  # give up waiting for the automatic forward of a channel post after this
# Telegram remembers the allowed_updates of the last getUpdates call, so every call sends the
# same full list; reactions are only delivered to a bot that is an admin of the chat.
ALLOWED_UPDATES = [
    "message", "message_reaction", "message_reaction_count", "callback_query", "my_chat_member",
]
HEART = "❤"
STOP_REACTION = "💩"  # on a Hearted copy: stop following the item; on a Post: dismiss it
DISMISSED_TEXT = "💩 Ausgeblendet"  # what a dismissed Post's message that cannot be deleted shows
MAX_FILE_BYTES = 256 * 1024  # largest file `download_file` accepts by default
# The button message before a Post shows the Post's title, so the one notification of the Post
# names the offer. It must be wide enough: Telegram sizes the buttons to the message, and a short
# text makes a narrow bubble that cuts the labels off, so a short title is padded with blanks
# Telegram does not trim. Then its callback data and labels.
BUTTONS_FALLBACK_TEXT = "Angebot"  # for a Post without a title
BUTTONS_MIN_WIDTH = 32  # characters: wide enough for both labels side by side
BUTTONS_PAD = "\u2800"  # Braille pattern blank: invisible, not trimmed
BUTTON_DELETE = "post:del"
BUTTON_HEART = "post:heart"
BUTTON_LABEL_DELETE = "🗑 Löschen"
BUTTON_LABEL_HEART = {False: "❤ Merken", True: "❤ Gemerkt"}
MEMBER_CACHE_S = 60.0  # how long an Admin chat membership answer (getChatMember) is believed
MEMBER_STATUSES = frozenset({"creator", "administrator", "member", "restricted"})


@dataclass(frozen=True)
class CommentTarget:
    """A channel whose posts get their body as comments in the linked discussion group."""

    channel_id: int
    discussion_id: int


class PostSender(Protocol):
    """What a Source may ask of Telegram: send, edit and delete Posts, warn the admin and edit a
    status message of the Admin chat.
    `Poster` implements it; the Orchestrator hands each Source a view that serialises the calls
    of all Sources onto the one bot."""

    def send_post(
        self, chat_id: int | str, key: PostKey, post: Post,
        on_progress: Callable[[SendProgress], None] = ...,
    ) -> None: ...

    def update_post(
        self, key: PostKey, chat_id: int | str, post: Post, surplus_text: str
    ) -> None: ...

    def delete_post(self, key: PostKey, stale_text: str) -> None: ...

    def mark_gone(self, key: PostKey, marker: str, replaces: str = "") -> None: ...

    def mark_post(self, key: PostKey, marker: str) -> None: ...

    def reply_to_post(
        self, key: PostKey, chat_id: int | str, text: str, *, in_channel: bool = False
    ) -> None: ...

    def send_warning(self, chat_id: int | str, text: str) -> None: ...

    def edit_message_text(self, chat_id: int | str, message_id: int, text: str) -> bool: ...


class Poster:
    """The one owner of the bot: sends Posts, reads reactions, edits and deletes Posts.

    `download` fetches the bytes of a Post photo URL. `on_hearted(key, hearted)` is called for
    every reaction on a mapped message, with whether its item is Hearted now (a message of any
    Post of the item carries a ❤: Hearted belongs to the item, not to one Post); it runs before
    the update is confirmed, so an error in it (e.g. a storage error) leaves the update to be
    redelivered. `on_dismissed(key)` is called when a 💩 dismisses a Post (the Post is deleted
    later, by `end_dismissed`): it lets the owner of the Post's Source act without waiting.

    `admin_chat()` is the id of the Admin chat (None while there is none); giving it switches the
    button messages on (see `_send_buttons`): without it no button message is sent and every
    callback query goes to `on_update`. Only members of the Admin chat may press the buttons (a
    private Admin chat: its one user).
    """

    def __init__(
        self,
        http: httpx.Client,
        token: str,
        sleep: Callable[[float], None],
        clock: Callable[[], float],
        store: PostStore,
        download: Callable[[str], bytes],
        on_hearted: Callable[[PostKey, bool], None] = lambda key, hearted: None,
        on_update: Callable[[dict[str, Any]], None] = lambda update: None,
        on_dismissed: Callable[[PostKey], None] = lambda key: None,
        hearted_chat: Callable[[], int | None] | None = None,
        admin_chat: Callable[[], int | None] | None = None,
    ) -> None:
        self._http = http
        self._token = token
        self._sleep = sleep
        self._clock = clock
        self._store = store
        self._download = download
        self._on_hearted = on_hearted
        self._on_update = on_update
        self._on_dismissed = on_dismissed
        self._hearted_chat = hearted_chat  # None: every chat's copies count (no Hearted chat known)
        # None: no button messages (nobody could be allowed to press them); else the id of the
        # Admin chat now, None while there is none
        self._admin_chat = admin_chat
        # (Admin chat, user) -> (asked at, is a member)
        self._members: dict[tuple[int, int], tuple[float, bool]] = {}
        self._labels: dict[tuple[int, int], bool] = {}  # button message -> the Hearted label shown
        self._last_send_end: float | None = None
        self._comments: dict[int | str, CommentTarget] = {}
        self._chat_ids: dict[int | str, int] = {}  # configured chat id -> numeric id (discover)
        self._offset = 0  # getUpdates offset: every update below it is confirmed

    @property
    def store(self) -> PostStore:
        return self._store

    def _pace(self) -> None:
        """Sleep only the remainder of TELEGRAM_MIN_GAP_S since the previous send finished."""
        # `sleep` may let other threads use this Poster meanwhile (the hub releases its lock), and
        # one of them may send: look again after waking. No yield between the last check and the
        # send, so the gap holds.
        while self._last_send_end is not None:
            remaining = TELEGRAM_MIN_GAP_S - (self._clock() - self._last_send_end)
            if remaining <= 0:
                return
            before = self._clock()
            self._sleep(remaining)
            if self._clock() == before:  # a sleep that does not move the clock (a test double)
                return

    def _post(
        self,
        url: str,
        data: dict[str, str] | None,
        files: dict[str, tuple[str, bytes, str]] | None,
        payload: dict[str, object] | None,
        paced: bool,
    ) -> httpx.Response:
        if not paced:  # getChat / getUpdates: neither delayed by nor counted for the send gap
            if files is not None:
                return self._http.post(url, data=data, files=files)
            return self._http.post(url, json=payload)
        self._pace()
        try:
            if files is not None:
                return self._http.post(url, data=data, files=files)
            return self._http.post(url, json=payload)
        finally:
            self._last_send_end = self._clock()

    def _call(
        self,
        method: str,
        *,
        data: dict[str, str] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
        payload: dict[str, object] | None = None,
        paced: bool = True,
    ) -> httpx.Response:
        url = f"{API}/bot{self._token}/{method}"
        payload = _with_formatting(payload) if payload is not None else None
        data = _with_formatting_data(data) if data is not None else None
        return send_with_retries(
            lambda: self._post(url, data, files, payload, paced), method, self._sleep
        )

    def _send_chunk(
        self, chat_id: int | str, chunk: str, reply_to: int | None = None, *, silent: bool = False
    ) -> httpx.Response:
        payload: dict[str, object] = {
            "chat_id": chat_id,
            "text": chunk,
            "link_preview_options": {"is_disabled": True},
        }
        if reply_to is not None:
            payload["reply_parameters"] = {"message_id": reply_to}
        if silent:
            payload["disable_notification"] = True
        return self._call("sendMessage", payload=payload)

    # ---- channel posts with the body as comments -----------------------------------------
    def discover(self, chat_ids: Iterable[int | str]) -> None:
        """Startup: ask Telegram what each target chat is (one getChat per distinct id).

        A channel with a linked discussion group switches to comments mode. Raises
        ChatLookupError, naming the chat, when a chat cannot be looked up.
        """
        for chat_id in dict.fromkeys(chat_ids):
            try:
                resp = self._call("getChat", payload={"chat_id": chat_id}, paced=False)
                chat = resp.json()["result"]
                kind, channel_id = chat.get("type"), chat["id"]
                linked = chat.get("linked_chat_id")
            except (TelegramError, ValueError, KeyError, TypeError, AttributeError) as exc:
                raise ChatLookupError(
                    f"cannot look up Telegram chat {chat_id} ({exc}). Is the bot a member of it "
                    "(for a channel: an admin)? Check the configured chat ids."
                ) from exc
            if isinstance(channel_id, int) and not isinstance(channel_id, bool):
                self._chat_ids[chat_id] = channel_id
            if kind != "channel":
                continue
            if isinstance(linked, int) and not isinstance(linked, bool):
                self._comments[chat_id] = CommentTarget(channel_id, linked)
                log.info(
                    "chat %s is a channel; descriptions go to its comment thread in %s",
                    chat_id, linked,
                )
            else:
                log.info(
                    "chat %s is a channel without a linked discussion group; descriptions "
                    "are posted as follow-up posts in the channel",
                    chat_id,
                )

    def _comment_target(self, chat_id: int | str) -> CommentTarget | None:
        """The comments mode of the chat: found by the id it was configured with, or by the
        numeric id of the channel (the Message map holds that one, for a Post whose Watch is
        paused or removed)."""
        target = self._comments.get(chat_id)
        if target is None and isinstance(chat_id, int):
            target = next((t for t in self._comments.values() if t.channel_id == chat_id), None)
        return target

    def _poll_updates(self, timeout: int = FORWARD_POLL_TIMEOUT_S) -> int:
        """One getUpdates call; records every automatic forward and every heart reaction seen.
        An update is confirmed (the offset moves past it) only once it was recorded; one that
        cannot be parsed is skipped for good. Returns how many updates were confirmed."""
        try:
            resp = self._call(
                "getUpdates",
                payload={
                    "offset": self._offset,
                    "timeout": timeout,
                    "allowed_updates": ALLOWED_UPDATES,
                },
                paced=False,
            )
        except TelegramError as exc:
            if exc.status_code == 409:
                raise TelegramError(
                    "getUpdates: HTTP 409 (a webhook is set for this bot; remove it with "
                    "deleteWebhook, comments mode and reactions need getUpdates)", 409,
                ) from exc
            raise
        try:
            updates = resp.json()["result"]
        except (ValueError, KeyError, TypeError):
            return 0
        confirmed = 0
        for update in updates:
            try:
                next_offset = int(update["update_id"]) + 1
            except (KeyError, TypeError, ValueError):
                continue  # not even an id: nothing to confirm
            previous = self._offset
            if next_offset <= previous:
                continue  # a poll nested in an earlier update's retry sleep handled it already
            # Confirmed BEFORE it is recorded: recording makes requests, whose retry sleeps let
            # another thread poll with the old offset and handle the same update again.
            self._offset = next_offset
            try:
                self._record_update(update)
            except (KeyError, TypeError, ValueError, AttributeError):
                log.warning("skipping malformed update %s", next_offset - 1)
            except Exception:  # a storage error, a failing handler: unconfirmed, delivered again
                if self._offset == next_offset:  # unless a nested poll went on past it meanwhile
                    self._offset = previous
                raise
            confirmed += 1
        return confirmed

    def poll_once(self, timeout: int) -> int:
        """One getUpdates call that waits up to `timeout` seconds for news; returns how many
        updates it confirmed. Updates that are neither forwards nor reactions (messages,
        button presses) go to `on_update`."""
        return self._poll_updates(timeout)

    def poll_reactions(self) -> None:
        """Drain every pending update without waiting: forwards and heart reactions are recorded
        (and reported through `on_hearted`)."""
        while self._poll_updates(0):
            pass

    def _record_update(self, update: dict[str, Any]) -> None:
        msg = update.get("message")
        if msg and msg.get("is_automatic_forward"):
            origin = msg["forward_origin"]
            if origin.get("type") == "channel":
                if self._store.button_post(int(origin["chat"]["id"]), int(origin["message_id"])):
                    # the forward of a button message is noise in the comments: delete it
                    if not self.delete_message(msg["chat"]["id"], int(msg["message_id"])):
                        log.warning("could not delete the forward %s/%s of a button message",
                                    msg["chat"]["id"], msg["message_id"])
                    return
                self._store.save_forward(
                    origin["chat"]["id"], origin["message_id"],
                    msg["chat"]["id"], msg["message_id"],
                )
            return
        query = update.get("callback_query")
        if query and self._admin_chat is not None and str(query.get("data")) in (
                BUTTON_DELETE, BUTTON_HEART):
            self._button_pressed(query)
            return
        if msg or query or update.get("my_chat_member"):
            self._on_update(update)  # the Orchestrator's business; confirmed once it took it
            return
        count = update.get("message_reaction_count")
        if count:  # channels: anonymous totals per reaction
            poos = sum(int(r.get("total_count", 0)) for r in count.get("reactions", [])
                       if _is_reaction(r.get("type"), STOP_REACTION))
            self._store.record_poo(int(count["chat"]["id"]), int(count["message_id"]), poos)
            if poos > 0:
                stopped = self._stop_copy(int(count["chat"]["id"]), int(count["message_id"]))
                if stopped is not None:  # any message of a Hearted copy: stop following
                    self._report(stopped)
                    return
                if self._dismiss(int(count["chat"]["id"]), int(count["message_id"])):
                    return
            hearted = any(
                _is_heart(r.get("type")) and int(r.get("total_count", 0)) > 0
                for r in count.get("reactions", [])
            )
            self._report(self._store.set_hearted(
                int(count["chat"]["id"]), int(count["message_id"]), hearted, from_count=True))
            return
        change = update.get("message_reaction")
        if change:  # groups / private chats: one user's change
            if (any(_is_reaction(r, STOP_REACTION) for r in change.get("new_reaction", []))
                    and not any(_is_reaction(r, STOP_REACTION) for r in change.get("old_reaction", []))):
                stopped = self._stop_copy(int(change["chat"]["id"]), int(change["message_id"]))
                if stopped is not None:
                    self._report(stopped)
                    return
                if self._dismiss(int(change["chat"]["id"]), int(change["message_id"])):
                    return
            now = any(_is_heart(r) for r in change.get("new_reaction", []))
            before = any(_is_heart(r) for r in change.get("old_reaction", []))
            if now or before:
                who = change.get("user") or change.get("actor_chat") or {}
                self._report(self._store.set_user_heart(
                    int(change["chat"]["id"]), int(change["message_id"]), int(who.get("id", 0)), now
                ))

    # ---- the button message of a Post --------------------------------------------------------
    def _may_press(self, user_id: int) -> bool:
        """Only people allowed to administer the watcher: the Admin chat's members (its one user
        when it is a private chat, whose id is the user's). A group's membership is asked of
        Telegram (getChatMember) and believed for MEMBER_CACHE_S. Any failure refuses."""
        admin = self._admin_chat() if self._admin_chat is not None else None
        if admin is None:
            return False
        if admin > 0:
            return user_id == admin
        known = self._members.get((admin, user_id))
        if known is not None and self._clock() - known[0] < MEMBER_CACHE_S:
            return known[1]
        try:
            member = self._call(
                "getChatMember", payload={"chat_id": admin, "user_id": user_id}, paced=False
            ).json()["result"]
            allowed = member["status"] in MEMBER_STATUSES and (
                member["status"] != "restricted" or bool(member.get("is_member", True)))
        except (TelegramError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("cannot tell whether user %s is in the Admin chat: %s", user_id, exc)
            return False
        self._members[(admin, user_id)] = (self._clock(), allowed)
        return allowed

    def _button_pressed(self, query: dict[str, Any]) -> None:
        """A tap on 🗑 or ❤ under a button message: always answered ("Nicht mehr da" when the
        press cannot be handled), and never raises: neither a malformed query nor a failing
        store nor Telegram's errors may keep the update unconfirmed (it would be handled again)."""
        try:
            text, alert = self._press(query)
        except Exception:  # noqa: BLE001 - answered, not redelivered
            log.exception("could not handle the button press %s", query.get("id"))
            text, alert = "Nicht mehr da", False
        try:
            self.answer_callback(str(query["id"]), text, show_alert=alert)
        except (TelegramError, KeyError) as exc:
            log.warning("could not answer the button press %s: %s", query.get("id"), exc)

    def _press(self, query: dict[str, Any]) -> tuple[str, bool]:
        """What the press does; the answer's text and whether it is an alert."""
        user = int(query["from"]["id"])
        if not self._may_press(user):
            log.info("button press by user %s refused: not in the Admin chat", user)
            return "Nicht erlaubt", True
        message = query.get("message") or {}
        chat_id, message_id = int(message["chat"]["id"]), int(message["message_id"])
        key = self._store.button_post(chat_id, message_id)
        if key is None:
            return "Nicht mehr da", False
        dismissed = self._store.is_dismissed(key)
        if query["data"] == BUTTON_DELETE:
            if not dismissed:
                self._dismiss(chat_id, message_id, cause="🗑 Löschen")
            # gone with the press, not at the Source's next turn: deleting needs no download
            self.end_dismissed(key.source, only=key)
            return "Gelöscht", False
        if dismissed:  # the Post is about to be deleted: a heart on it would count for nothing
            return "Nicht mehr da", False
        if self._store.is_item_hearted(key.source, key.item_id):
            self._report(self._store.clear_hearts(key))
            return "Nicht mehr gemerkt", False
        self._report(self._store.set_button_heart(chat_id, message_id))
        return "Gemerkt", False

    @staticmethod
    def _keyboard(hearted: bool) -> dict[str, Any]:
        return {"inline_keyboard": [[
            {"text": BUTTON_LABEL_DELETE, "callback_data": BUTTON_DELETE},
            {"text": BUTTON_LABEL_HEART[hearted], "callback_data": BUTTON_HEART},
        ]]}

    def _has_buttons(self, key: PostKey) -> bool:
        return any(r.role == "buttons" for r in self._store.messages(key))

    def _send_buttons(self, chat_id: int | str, key: PostKey, post: Post) -> None:
        """The message right before a Post that shows its title and carries its 🗑 / ❤ buttons,
        mapped as role "buttons" (so every deletion of the Post deletes it too, a reaction on it
        counts for the Post, and edits of the Post leave it alone). It is the one message of the
        Post that notifies (the Post's own messages after it are silent), so the notification
        names the offer. Not for a Hearted copy, nor without an Admin chat (nobody may press),
        nor twice for one Post."""
        if (self._admin_chat is None or self._admin_chat() is None or is_copy_watch(key.watch)
                or self._has_buttons(key)):
            return
        hearted = self._store.is_item_hearted(key.source, key.item_id)
        text = buttons_text(post)
        try:
            resp = self._call("sendMessage", payload={
                "chat_id": chat_id, "text": text, "reply_markup": self._keyboard(hearted),
                "link_preview_options": {"is_disabled": True},
            })
        except TelegramError as exc:  # the Post is complete without them: not worth a retry
            log.warning("could not send the buttons of the Post %s: %s", key, exc)
            return
        sent = [SentMessage(c, m, "buttons", 0, None, text)
                for c, m in self._sent_messages(resp, chat_id)]
        self._store.add_messages(key, sent)
        for row in sent:
            self._labels[(row.chat_id, row.message_id)] = hearted

    def _sync_buttons(self, key: PostKey) -> None:
        """The Hearted state of the item changed: every live Post of it shows it in its ❤ label.
        Best effort: a failed or pointless edit (message gone, not modified) is only logged."""
        hearted = self._store.is_item_hearted(key.source, key.item_id)
        for post_key in self._store.posts_of_item(key.source, key.item_id):
            if self._store.is_dismissed(post_key):
                continue
            for row in self._store.messages(post_key):
                if row.role != "buttons" or self._labels.get((row.chat_id, row.message_id)) == hearted:
                    continue
                try:
                    self._call("editMessageReplyMarkup", paced=False, payload={
                        "chat_id": row.chat_id, "message_id": row.message_id,
                        "reply_markup": self._keyboard(hearted)})
                    self._labels[(row.chat_id, row.message_id)] = hearted
                except TelegramError as exc:
                    if exc.status_code == 400 and "message is not modified" in _description(exc):
                        # already as wanted (e.g. after a restart forgot what was shown)
                        log.debug("buttons %s/%s already show the label",
                                  row.chat_id, row.message_id)
                        self._labels[(row.chat_id, row.message_id)] = hearted
                        continue
                    log.warning("could not update the buttons %s/%s: %s",
                                row.chat_id, row.message_id, exc)

    def _stop_copy(self, chat_id: int, message_id: int) -> tuple[PostKey, bool] | None:
        """A 💩 on a copy stops it only in the current Hearted chat (when the Poster knows it):
        copies in a former chat, or with no Hearted chat set, are left alone."""
        if self._hearted_chat is None:
            return self._store.stop_copy(chat_id, message_id)
        current = self._hearted_chat()
        if current is None:
            return None
        return self._store.stop_copy(chat_id, message_id, current_chat=current)

    def repair_swallowed_poos(self) -> None:
        """Once at start: dismiss the Posts that carry a recorded 💩 but were never dismissed
        (an older rule only dismissed on a rising total). Their Sources delete them as for any
        dismissal; the hearts taken off are reported."""
        for key, news in self._store.dismiss_poo_seen():
            log.info("💩 seen earlier dismisses the Post %s", key)
            self._report(news)

    def _dismiss(self, chat_id: int, message_id: int, cause: str = "💩") -> bool:
        """A 💩 (or `cause`, e.g. the 🗑 button) on a message of a Watch's Post: record that the
        item is dismissed for the Watch (the Post is deleted later, by `end_dismissed`, in the
        Source's own turn; the 🗑 button calls it at once). `cause` names it in the log. Reports
        the hearts it took off. True when the message belongs to a Post (even a dismissed one)."""
        known = self._store.has_post_message(chat_id, message_id)
        if not known:
            log.debug("💩 on %s/%s ignored: not a Post message", chat_id, message_id)
            return False
        key = self._store.post_key(chat_id, message_id)
        fresh = key is not None and not self._store.is_dismissed(key)
        self._report(self._store.dismiss_post(chat_id, message_id))
        if key is not None and fresh:
            log.info("%s dismisses the Post %s", cause, key)
            self._on_dismissed(key)
        return True

    def end_dismissed(self, source: str, only: PostKey | None = None) -> None:
        """Delete every Post of the Source that was dismissed with a 💩 and is not deleted yet
        (the messages, in comments mode the forward and the description comments too), or only
        `only` when given (if it is pending). A message Telegram refuses to delete shows
        `DISMISSED_TEXT`; a failure that may pass (network, 5xx) leaves the Post pending for
        the next call. Raises nothing."""
        for key in self._store.pending_dismissals(source):
            if only is not None and key != only:
                continue
            was_hearted = self._store.is_item_hearted(key.source, key.item_id)
            try:
                self.delete_post(key, DISMISSED_TEXT)
            except TelegramError as exc:
                if exc.status_code not in (400, 403):
                    log.warning("deleting the dismissed Post %s failed: %s", key, exc)
                    continue
                log.warning("could not delete the dismissed Post %s (%s); marking it", key, exc)
                try:
                    self.mark_gone(key, DISMISSED_TEXT + "\n")
                except TelegramError as again:
                    log.warning("could not mark the dismissed Post %s either: %s", key, again)
            self._report(self._store.finish_dismissal(key, was_hearted=was_hearted))
            log.info("deleted the dismissed Post %s", key)

    def _report(self, result: tuple[PostKey, bool] | None) -> None:
        if result is not None:
            self._on_hearted(*result)
            if self._admin_chat is not None:
                self._sync_buttons(result[0])

    def _find_forward(self, target: CommentTarget, post_ids: tuple[int, ...]) -> int:
        """Message id, in the discussion group, of the forward of this post (the first album
        item that has one). Looks in the store first, then long-polls getUpdates for up to
        FORWARD_WAIT_S on the injected clock."""
        deadline = self._clock() + FORWARD_WAIT_S
        while True:
            for post_id in post_ids:
                found = self._store.get_forward(target.channel_id, post_id)
                if found is not None and found[0] == target.discussion_id:
                    return found[1]
            if self._clock() >= deadline:
                raise ForwardNotFound(
                    f"the automatic forward of channel post {post_ids[0]} did not appear in "
                    f"discussion group {target.discussion_id} within {FORWARD_WAIT_S:.0f} s"
                )
            self._poll_updates()

    @staticmethod
    def _message_ids(resp: httpx.Response) -> tuple[int, ...]:
        try:
            result = resp.json()["result"]
            messages = result if isinstance(result, list) else [result]
            ids = tuple(int(m["message_id"]) for m in messages)
        except (ValueError, KeyError, TypeError) as exc:
            raise TelegramError("response has no message id") from exc
        if not ids:
            raise TelegramError("response has no message id")
        return ids

    @staticmethod
    def _sent_messages(resp: httpx.Response, fallback: int | str) -> list[tuple[int, int]]:
        """(chat id, message id) of every message in a send response; empty if unreadable
        (the Post is then simply not tracked)."""
        try:
            result = resp.json()["result"]
            messages = result if isinstance(result, list) else [result]
            out: list[tuple[int, int]] = []
            for m in messages:
                chat = m.get("chat", {}).get("id", fallback)
                out.append((int(chat), int(m["message_id"])))
            return out
        except (ValueError, KeyError, TypeError, AttributeError):
            log.warning("cannot read message ids from the response; post is not tracked")
            return []

    def send_text(self, chat_id: int | str, text: str) -> None:
        for chunk in split_text(text):
            self._send_chunk(chat_id, chunk)

    def send_warning(self, chat_id: int | str, text: str) -> None:
        self.send_text(chat_id, text)

    def send_message(
        self, chat_id: int | str, text: str, *, parse_mode: str | None = None,
        reply_markup: dict[str, Any] | None = None, paced: bool = True,
    ) -> int | None:
        """One message of at most MESSAGE_LIMIT characters, optionally formatted ("HTML") and
        with an inline keyboard (`{"inline_keyboard": [[{"text": ..., "callback_data": ...}]]}`).
        Returns the id of the message sent (None when Telegram's answer has none). `paced=False`
        (interactive chat traffic) neither waits for the send gap nor counts for it."""
        payload: dict[str, object] = {
            "chat_id": chat_id, "text": text, "link_preview_options": {"is_disabled": True},
        }
        if parse_mode is not None:
            payload["parse_mode"] = parse_mode
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        resp = self._call("sendMessage", payload=payload, paced=paced)
        try:
            message_id = resp.json()["result"]["message_id"]
        except (ValueError, KeyError, TypeError):
            return None
        return message_id if isinstance(message_id, int) else None

    def edit_message_text(
        self, chat_id: int | str, message_id: int, text: str, *,
        reply_markup: dict[str, Any] | None = None, paced: bool = True,
        parse_mode: str | None = None,
    ) -> bool:
        """Replace the text (and the inline keyboard: none given removes it) of a message the
        bot sent; `parse_mode` ("HTML") as in `send_message`. "Message is not modified" counts
        as done; False when the message no longer exists (the caller may send a new one). Other
        failures raise TelegramError. `paced` as in `send_message`."""
        payload: dict[str, object] = {
            "chat_id": chat_id, "message_id": message_id, "text": text,
            "link_preview_options": {"is_disabled": True},
            "reply_markup": reply_markup if reply_markup is not None else {"inline_keyboard": []},
        }
        if parse_mode is not None:
            payload["parse_mode"] = parse_mode
        try:
            self._call("editMessageText", payload=payload, paced=paced)
        except TelegramError as exc:
            description = _description(exc)
            if exc.status_code == 400 and "message is not modified" in description:
                return True
            if exc.status_code == 400 and "message to edit not found" in description:
                return False
            raise
        return True

    def edit_message_reply_markup(self, chat_id: int | str, message_id: int) -> None:
        """Best effort: remove the inline keyboard of a message (for one Telegram will not
        delete). Failures are logged, never raised."""
        try:
            self._call("editMessageReplyMarkup", paced=False, payload={
                "chat_id": chat_id, "message_id": message_id,
                "reply_markup": {"inline_keyboard": []},
            })
        except TelegramError as exc:
            log.warning("could not remove the keyboard of message %s/%s: %s",
                        chat_id, message_id, exc)

    def delete_message(self, chat_id: int | str, message_id: int) -> bool:
        """Best effort: delete a message (one of the bot's, or a user's where the bot has the
        right). False when it could not be deleted or was gone already; never raises."""
        try:
            return self._try_delete(int(chat_id), message_id, paced=False) == "deleted"
        except (TelegramError, ValueError) as exc:
            log.warning("could not delete message %s/%s: %s", chat_id, message_id, exc)
            return False

    def set_my_commands(
        self, chat_id: int | str, commands: Sequence[tuple[str, str]]
    ) -> None:
        """The command list `commands` ((name, description) pairs, in order) that only this chat
        sees in Telegram's command menu (`BotCommandScopeChat`)."""
        self._call("setMyCommands", paced=False, payload={
            "commands": [{"command": name, "description": text} for name, text in commands],
            "scope": {"type": "chat", "chat_id": chat_id},
        })

    def delete_my_commands(self, chat_id: int | str) -> None:
        """Remove the command list of `set_my_commands` for this chat."""
        self._call("deleteMyCommands", paced=False, payload={
            "scope": {"type": "chat", "chat_id": chat_id},
        })

    def leave_chat(self, chat_id: int | str) -> None:
        """The bot leaves a group or channel."""
        self._call("leaveChat", payload={"chat_id": chat_id}, paced=False)

    def send_document(
        self, chat_id: int | str, filename: str, content: bytes, caption: str | None = None,
        *, paced: bool = True,
    ) -> None:
        data = {"chat_id": str(chat_id)}
        if caption is not None:
            data["caption"] = caption
        self._call(
            "sendDocument", data=data, files={"document": (filename, content, "text/plain")},
            paced=paced,
        )

    def download_file(self, file_id: str, *, max_bytes: int = MAX_FILE_BYTES) -> bytes:
        """The content of a file a user sent to the bot (getFile, then the file host). Raises
        TelegramError when it cannot be had or is larger than `max_bytes`."""
        try:
            info = self._call("getFile", payload={"file_id": file_id}, paced=False).json()["result"]
            path, size = str(info["file_path"]), info.get("file_size")
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise TelegramError("getFile: malformed response from Telegram") from exc
        if isinstance(size, int) and size > max_bytes:
            raise TelegramError(f"the file is too large ({size} bytes; at most {max_bytes})")
        url = f"{API}/file/bot{self._token}/{path}"
        content = send_with_retries(lambda: self._http.get(url), "file download", self._sleep).content
        if len(content) > max_bytes:
            raise TelegramError(f"the file is too large (at most {max_bytes} bytes)")
        return content

    def bot_username(self) -> str:
        """The bot's `@name` without the `@` (getMe)."""
        try:
            return str(self._call("getMe", payload={}, paced=False).json()["result"]["username"])
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise TelegramError("getMe: malformed response from Telegram") from exc

    def answer_callback(
        self, query_id: str, text: str | None = None, *, show_alert: bool = False
    ) -> None:
        """Stop the spinner of a pressed button (optionally with a short toast, or a dialog the
        user must close: `show_alert`)."""
        payload: dict[str, object] = {"callback_query_id": query_id}
        if text is not None:
            payload["text"] = text
        if show_alert:
            payload["show_alert"] = True
        self._call("answerCallbackQuery", payload=payload, paced=False)

    def _download_photos(self, post: Post, tmp: str) -> list[tuple[str, bytes, str]]:
        photos: list[tuple[str, bytes, str]] = []
        for i, photo_url in enumerate(post.photos[:ALBUM_LIMIT]):
            try:
                content = self._download(photo_url)
            except Exception:  # noqa: BLE001 - a missing photo must not block the alert
                continue
            path = Path(tmp) / f"photo{i}.jpg"
            path.write_bytes(content)
            photos.append((path.name, path.read_bytes(), photo_url))
        return photos

    def send_post(
        self,
        chat_id: int | str,
        key: PostKey,
        post: Post,
        on_progress: Callable[[SendProgress], None] = lambda p: None,
    ) -> None:
        """Send album (if any) and body; resume after the progress stored for `key`.

        For a channel with a linked discussion group (see `discover`) the album, or a
        text-only header, is the channel post and the body goes into the discussion
        group as replies to the post's automatic forward, i.e. into its comment thread.

        After every request Telegram confirmed, the progress and the new messages are stored
        (PostStore.save_progress) and `on_progress` is called. Raises TelegramError; whatever
        was confirmed before stays confirmed.
        """
        target = self._comment_target(chat_id)
        progress = self._store.progress(key)
        fresh = not progress.album_sent and progress.chunks_sent == 0
        if fresh and not self._store.messages(key):
            shown = self._shown_elsewhere(chat_id, key)
            if shown is not None:
                log.info("not posting %s: the Post of Watch %r shows the item in chat %s already",
                         key, shown.watch, chat_id)
                return
        if fresh and not self._store.is_posted(key):
            # the button message goes first: its title is what the notification shows
            self._send_buttons(chat_id, key, post)
        silent = self._has_buttons(key)  # it notified: the Post itself comes quietly

        def confirmed(new: SendProgress) -> SendProgress:
            self._store.save_progress(key, new)
            on_progress(new)
            return replace(new, sent=())

        with tempfile.TemporaryDirectory(prefix="tgpost-") as tmp:
            # Once anything was sent, the delivery mode (album vs text-only) is fixed.
            photos = self._download_photos(post, tmp) if fresh else []
            if photos:
                caption = album_caption(post)
                media = [
                    {
                        "type": "photo",
                        "media": f"attach://{name}",
                        **({"caption": caption} if i == 0 else {}),
                    }
                    for i, (name, _, _) in enumerate(photos)
                ]
                resp = self._call(
                    "sendMediaGroup",
                    data={"chat_id": str(chat_id), "media": json.dumps(media),
                          **({"disable_notification": "true"} if silent else {})},
                    files={name: (name, body, "image/jpeg") for name, body, _ in photos},
                )
                post_ids = self._message_ids(resp) if target is not None else ()
                sent = tuple(
                    SentMessage(c, m, "album", i, photos[i][2], caption if i == 0 else None)
                    for i, (c, m) in enumerate(self._sent_messages(resp, chat_id)[: len(photos)])
                )
                progress = confirmed(replace(
                    progress, album_sent=True, post_ids=post_ids, sent=sent
                ))
        if target is not None and fresh and not progress.album_sent:
            # comments mode without photos: the header alone is the channel post
            header = header_text(post)
            resp = self._send_chunk(chat_id, header, silent=silent)
            sent = tuple(
                SentMessage(c, m, "header", 0, None, header)
                for c, m in self._sent_messages(resp, chat_id)
            )
            progress = confirmed(replace(
                progress, album_sent=True, post_ids=self._message_ids(resp),
                sent=sent,
            ))
        if progress.album_sent:
            text = post.text
        else:
            text = header_text(post)
            if post.text:
                text += "\n\n" + post.text
        chunks = split_text(text)
        pending = range(progress.chunks_sent, len(chunks))
        dest, reply_to = chat_id, None
        if target is not None and progress.post_ids and pending:
            reply_to = self._find_forward(target, progress.post_ids)
            dest = target.discussion_id
        for i in pending:
            try:
                resp = self._send_chunk(dest, chunks[i], reply_to, silent=silent)
            except TelegramError as exc:
                if reply_to is not None and _is_access_error(exc):
                    raise DiscussionAccessError(
                        f"{exc}: the bot may not write into discussion group {dest}", exc.status_code
                    ) from exc
                raise
            role, pos = ("desc", i) if progress.album_sent else (("header", 0) if i == 0 else ("desc", i - 1))
            sent = tuple(
                SentMessage(c, m, role, pos, None, chunks[i])
                for c, m in self._sent_messages(resp, dest)
            )
            progress = confirmed(replace(progress, chunks_sent=i + 1, sent=sent))

    def _shown_elsewhere(self, chat_id: int | str, key: PostKey) -> PostKey | None:
        """The Post of another Watch that already shows the same item in the same chat (one
        offer that matches several Watches is posted there once), or None. Not for a Hearted
        copy; a chat whose numeric id is not known (not discovered) never matches."""
        if is_copy_watch(key.watch):
            return None
        chat = chat_id if isinstance(chat_id, int) else self._chat_ids.get(chat_id)
        if chat is None:
            return None
        return next((other for other in self._store.posts_of_item(key.source, key.item_id)
                     if other.watch != key.watch and self._store.is_posted(other)
                     and self._store.chat_of(other) == chat), None)

    # ---- keeping posts up to date --------------------------------------------------------
    def _edit(self, row: SentMessage, method: str, **kw: Any) -> bool:
        """One edit call. "message is not modified" counts as success; a message that no longer
        exists is dropped from the map (False). Any other failure raises TelegramError."""
        try:
            self._call(method, **kw)
        except TelegramError as exc:
            text = _description(exc)
            if exc.status_code == 400 and "message is not modified" in text:
                return True
            if exc.status_code == 400 and "message to edit not found" in text:
                log.warning("message %s/%s no longer exists; dropped from the map",
                            row.chat_id, row.message_id)
                self._forget(row)
                return False
            raise
        return True

    def _forget(self, row: SentMessage) -> None:
        """Drop a message that is gone from the map. When that was the last content message of
        its Post, the Post is gone: its button message is deleted too (it would only keep a Post
        that must be sent again looking posted)."""
        key = self._store.post_key(row.chat_id, row.message_id)
        self._store.delete_message(row.chat_id, row.message_id)
        if key is None or self._store.is_posted(key):
            return
        for button in [r for r in self._store.messages(key) if r.role == "buttons"]:
            try:
                self._delete(button)
            except TelegramError as exc:
                log.warning("could not delete the buttons %s/%s: %s",
                            button.chat_id, button.message_id, exc)

    def _edit_text(self, row: SentMessage, text: str) -> None:
        done = self._edit(row, "editMessageText", payload={
            "chat_id": row.chat_id, "message_id": row.message_id, "text": text,
            "link_preview_options": {"is_disabled": True},
        })
        if done:
            self._store.update_message(row.chat_id, row.message_id, text=text)

    def _edit_caption(self, row: SentMessage, caption: str) -> None:
        done = self._edit(row, "editMessageCaption", payload={
            "chat_id": row.chat_id, "message_id": row.message_id, "caption": caption,
        })
        if done:
            self._store.update_message(row.chat_id, row.message_id, text=caption)

    def _fetch_photo(self, photo_url: str) -> bytes | None:
        try:
            return self._download(photo_url)
        except Exception:  # noqa: BLE001 - retried next cycle
            log.warning("could not download %s; photo update retried next cycle", photo_url)
            return None

    def _edit_media(
        self, row: SentMessage, photo_url: str, caption: str | None, body: bytes | None = None
    ) -> bool:
        """Replace the photo of a message (multipart attach://). Slot 0 passes its caption along,
        because editMessageMedia would otherwise drop it. `body` is the photo when the caller
        has downloaded it already."""
        body = body if body is not None else self._fetch_photo(photo_url)
        if body is None:
            return False
        media: dict[str, str] = {"type": "photo", "media": "attach://photo.jpg"}
        if caption is not None:
            media["caption"] = caption
        done = self._edit(
            row, "editMessageMedia",
            data={"chat_id": str(row.chat_id), "message_id": str(row.message_id),
                  "media": json.dumps(media)},
            files={"photo.jpg": ("photo.jpg", body, "image/jpeg")},
        )
        if done:
            self._store.update_message(row.chat_id, row.message_id, photo_url=photo_url, text=caption)
        return done

    def _try_delete(self, chat_id: int, message_id: int, *, paced: bool = True) -> str:
        """deleteMessage: "deleted", "missing" (already gone) or "undeletable" (Telegram refuses
        for good: too old, or no delete right). Any other failure raises TelegramError."""
        try:
            self._call("deleteMessage", paced=paced,
                       payload={"chat_id": chat_id, "message_id": message_id})
        except TelegramError as exc:
            text = _description(exc)
            if exc.status_code == 400 and "message to delete not found" in text:
                return "missing"
            if exc.status_code == 400 and "can't be deleted" in text:
                log.warning("message %s/%s cannot be deleted", chat_id, message_id)
                return "undeletable"
            raise
        return "deleted"

    def _neutralise(self, row: SentMessage, text: str) -> None:
        """Best effort: replace what a message that cannot be deleted shows. Failures are ignored."""
        payload: dict[str, object]
        if row.role == "buttons":  # its text means nothing: only the buttons must go
            self.edit_message_reply_markup(row.chat_id, row.message_id)
            return
        if row.role in ("album", "extra"):
            method, payload = "editMessageCaption", {"caption": text}
        else:
            method = "editMessageText"
            payload = {"text": text, "link_preview_options": {"is_disabled": True}}
        try:
            self._call(method, payload={
                "chat_id": row.chat_id, "message_id": row.message_id, **payload})
        except TelegramError as exc:
            log.warning("could not neutralise message %s/%s: %s", row.chat_id, row.message_id, exc)

    def _delete(self, row: SentMessage, stale_text: str | None = None) -> None:
        """Delete one mapped message (and, for a channel post, its forward in the discussion
        group). A message Telegram refuses to delete is edited to `stale_text` (best effort) and
        dropped from the map like a deleted one, so it never blocks the rest of an operation."""
        forward = self._store.get_forward(row.chat_id, row.message_id)
        if forward is not None:
            self._try_delete(*forward)  # not found / undeletable: nothing more to do about it
            self._store.delete_forward(row.chat_id, row.message_id)
        if self._try_delete(row.chat_id, row.message_id) == "undeletable" and stale_text is not None:
            self._neutralise(row, stale_text)
        self._forget(row)

    def _delete_keeping_map(self, row: SentMessage) -> bool:
        """Delete one mapped message; False (nothing touched, row stays in the map) when Telegram
        refuses for good. A message that is already gone counts as deleted. Its forward is only
        deleted once the message itself is gone."""
        if self._try_delete(row.chat_id, row.message_id) == "undeletable":
            return False
        forward = self._store.get_forward(row.chat_id, row.message_id)
        if forward is not None:
            self._try_delete(*forward)
            self._store.delete_forward(row.chat_id, row.message_id)
        self._forget(row)
        return True

    def delete_post(self, key: PostKey, stale_text: str) -> None:
        """Delete every message of the Post at once: one `deleteMessages` call per chat (and per
        100 messages), unpaced, the chat the Post was sent to first (album, header, extras,
        buttons), then the discussion group (the forwards and the description comments), so what
        the user sees vanishes together. When Telegram refuses a call (400/403), that chat's
        messages are deleted one by one instead: one already gone counts as deleted, one that
        cannot be deleted is edited to `stale_text` and dropped from the map. Raises
        TelegramError on any other failure (network, 5xx); messages deleted before it are gone
        from the map."""
        rows = self._store.messages(key)
        target = list(dict.fromkeys(r.chat_id for r in rows if r.role != "desc"))
        for chat in target:
            mine = [r for r in rows if r.chat_id == chat]
            if self._delete_many(chat, [r.message_id for r in mine]):
                for r in mine:
                    self._store.delete_message(r.chat_id, r.message_id)
            else:
                for r in mine:
                    self._delete(r, stale_text)
        # the forwards of the Post's messages (kept until now) and its description comments
        left = [r for r in rows if r.chat_id not in target]
        forwards: dict[int, list[tuple[int, int, int]]] = {}  # chat -> (channel, message, forward)
        for r in rows:
            fwd = self._store.get_forward(r.chat_id, r.message_id)
            if fwd is not None:
                forwards.setdefault(fwd[0], []).append((r.chat_id, r.message_id, fwd[1]))
        for chat in dict.fromkeys([*forwards, *(r.chat_id for r in left)]):
            mine = [r for r in left if r.chat_id == chat]
            fwds = forwards.get(chat, [])
            ids = [f for _, _, f in fwds] + [r.message_id for r in mine]
            if self._delete_many(chat, ids):
                for c, m, _ in fwds:
                    self._store.delete_forward(c, m)
                for r in mine:
                    self._store.delete_message(r.chat_id, r.message_id)
                continue
            for c, m, f in fwds:
                self._try_delete(chat, f)
                self._store.delete_forward(c, m)
            for r in mine:
                self._delete(r, stale_text)

    def _delete_many(self, chat_id: int, message_ids: list[int]) -> bool:
        """deleteMessages in chunks of 100, unpaced. False when Telegram refuses (400/403: the
        caller falls back to one message at a time); other failures raise TelegramError."""
        for i in range(0, len(message_ids), DELETE_BATCH):
            try:
                self._call("deleteMessages", paced=False, payload={
                    "chat_id": chat_id, "message_ids": message_ids[i:i + DELETE_BATCH]})
            except TelegramError as exc:
                if exc.status_code not in (400, 403):
                    raise
                log.warning("deleteMessages on %s refused (%s); deleting one by one", chat_id, exc)
                return False
        return True

    def mark_gone(self, key: PostKey, marker: str, replaces: str = "") -> None:
        """Put `marker` in front of the Post's caption / header, then stop tracking its messages.
        A caption that starts with `replaces` (an earlier marker) loses it first."""
        rows = self._store.messages(key)
        first = next((r for r in rows if r.role == "album" and r.pos == 0), None)
        first = first or next((r for r in rows if r.role == "header"), None)
        if first is not None and not (first.text or "").startswith(marker):
            old = first.text or ""
            if replaces and old.startswith(replaces):
                old = old[len(replaces):]
            if first.role == "album":
                self._edit_caption(first, marked_caption(old, marker))
            else:
                self._edit_text(first, (marker + old)[:MESSAGE_LIMIT])
        for row in [r for r in rows if r.role == "buttons"]:  # the buttons of a gone Post: no use
            try:
                self._delete(row, marker)
            except TelegramError as exc:
                log.warning("could not delete the buttons %s/%s: %s",
                            row.chat_id, row.message_id, exc)
        self._store.delete_messages(key)

    def mark_post(self, key: PostKey, marker: str) -> None:
        """Put `marker` on a line of its own in front of the Post's caption / header and keep
        tracking it. Done once: a caption that starts with `marker` is left as it is. Does
        nothing for a Post that is not tracked. Raises TelegramError."""
        rows = self._store.messages(key)
        first = next((r for r in rows if r.role == "album" and r.pos == 0), None)
        first = first or next((r for r in rows if r.role == "header"), None)
        if first is None or (first.text or "").startswith(marker):
            return
        old = first.text or ""
        stem = marker.split(" https://")[0]
        if old.startswith(stem + " https://") and "\n" in old:  # a marker of an earlier copy
            old = old.split("\n", 1)[1]
        if first.role == "album":
            self._edit_caption(first, marked_caption(old, marker + "\n"))
        else:
            self._edit_text(first, (marker + "\n" + old)[:MESSAGE_LIMIT])

    def reply_to_post(
        self, key: PostKey, chat_id: int | str, text: str, *, in_channel: bool = False
    ) -> None:
        """Send `text` as a reply to the Post: in its chat, or in the comment thread under its
        channel post in comments mode. `in_channel`: in comments mode reply to the channel
        post itself, not in the comment thread (a Change notice that must be seen in the
        channel). Does nothing for a Post that is not tracked."""
        rows = self._content(key)
        if not rows:
            return
        target = None if in_channel else self._comment_target(chat_id)
        has_album = any(r.role == "album" for r in rows)
        kind = "album" if has_album else ("header_post" if target is not None else "text")
        dest, reply_to = self._destination(kind, target, rows, reply_in_chat=True)
        try:
            self._send_chunk(dest, text, reply_to)
        except TelegramError as exc:
            if reply_to is not None and target is not None and _is_access_error(exc):
                raise DiscussionAccessError(
                    f"{exc}: the bot may not write into discussion group {dest}", exc.status_code
                ) from exc
            raise

    def _content(self, key: PostKey) -> list[SentMessage]:
        """The messages of the Post that are its content (not its button message): what edits,
        replies and "is it posted" go by."""
        return [r for r in self._store.messages(key) if r.role != "buttons"]

    def _planned_texts(self, kind: str, post: Post) -> list[tuple[str, int, str]]:
        """(role, pos, text) of every text message the post should consist of."""
        if kind == "album":
            return [("desc", i, c) for i, c in enumerate(split_text(post.text))]
        if kind == "header_post":
            header = [("header", 0, header_text(post))]
            return header + [("desc", i, c) for i, c in enumerate(split_text(post.text))]
        text = header_text(post)
        if post.text:
            text += "\n\n" + post.text
        chunks = split_text(text)
        return [("header", 0, chunks[0])] + [("desc", i - 1, c) for i, c in enumerate(chunks) if i]

    def update_post(
        self, key: PostKey, chat_id: int | str, post: Post, surplus_text: str
    ) -> None:
        """Bring the messages of an already sent Post in line with `post`.

        Edits caption / header, body chunks and photos in place, sends or deletes messages for
        added or removed chunks / photos (photos that do not fit the album go after the body).
        A body chunk that cannot be deleted is edited to `surplus_text`. The map is updated
        after every confirmed request, so a failure (TelegramError) leaves exactly the
        unconfirmed part for the next call.
        """
        store = self._store
        rows = self._content(key)
        if not rows:
            return
        target = self._comment_target(chat_id)
        album = [r for r in rows if r.role == "album"]
        kind = "album" if album else ("header_post" if target is not None else "text")
        photos = post.photos

        # 1. album photos and the caption on slot 0
        keep = 0
        if album:
            desired = photos[:ALBUM_LIMIT]
            keep = min(len(album), max(len(desired), 1))
            caption = album_caption(post)
            for i, row in enumerate(album[:keep]):
                media_done = False
                if i < len(desired) and row.photo_url != desired[i]:
                    media_done = self._edit_media(row, desired[i], caption if i == 0 else None)
                if i == 0 and not media_done and row.text != caption:
                    self._edit_caption(row, caption)
            for row in album[keep:]:
                self._delete(row)

        # 2. header and body chunks
        planned = self._planned_texts(kind, post)
        existing = {(r.role, r.pos): r for r in rows if r.role in ("header", "desc")}
        for role, pos, text in planned:
            current = existing.get((role, pos))
            if current is not None and current.text != text:
                self._edit_text(current, text)
        wanted = {(role, pos) for role, pos, _ in planned}
        for slot, stale in existing.items():
            if slot not in wanted:
                self._delete(stale, surplus_text if stale.role == "desc" else None)
        new_chunks = [(pos, text) for role, pos, text in planned
                      if role == "desc" and ("desc", pos) not in existing]
        extras = [r for r in rows if r.role == "extra"]
        # New chunks would land behind the extra photos: take those away first and send them
        # again after the chunks (all of them, so step 3 treats the whole set as new).
        resend = bool(new_chunks and extras)
        if resend:
            for row in extras:
                self._delete(row)
        if new_chunks:
            dest, reply_to = self._destination(kind, target, rows, reply_in_chat=False)
            for pos, text in new_chunks:
                try:
                    resp = self._send_chunk(dest, text, reply_to)
                except TelegramError as exc:
                    if reply_to is not None and _is_access_error(exc):
                        raise DiscussionAccessError(
                            f"{exc}: the bot may not write into discussion group {dest}",
                            exc.status_code,
                        ) from exc
                    raise
                store.add_messages(key, [
                    SentMessage(c, m, "desc", pos, None, text)
                    for c, m in self._sent_messages(resp, dest)
                ])

        # 3. extra photos (those that do not fit the album), after the body
        old = [] if resend else extras
        want = photos[keep:]
        if len(want) > len(old) and old[(len(old) // ALBUM_LIMIT) * ALBUM_LIMIT:]:
            self._merge_extras(key, kind, target, rows, old, want)
            return
        for row, photo_url in zip(old, want, strict=False):
            if row.photo_url != photo_url:
                self._edit_media(row, photo_url, None)
        for row in old[len(want):]:
            self._delete(row)
        new = want[len(old):]
        if new:
            bodies = self._fetch_all(new)
            if bodies is not None:
                dest, reply_to = self._destination(kind, target, rows, reply_in_chat=True)
                self._send_extras(key, dest, reply_to, new, bodies, base=len(old))

    def _merge_extras(
        self, key: PostKey, kind: str, target: CommentTarget | None,
        rows: list[SentMessage], old: list[SentMessage], want: tuple[str, ...],
    ) -> None:
        """New photos arrived and the last group of extras is not full. Telegram cannot add to an
        album, so that group is deleted and sent again together with the new photos (one post).
        Full groups are never touched. A message that cannot be deleted (48 h limit) stays, with
        everything before it, and only what follows it is sent as one album."""
        start = (len(old) // ALBUM_LIMIT) * ALBUM_LIMIT
        for row, photo_url in zip(old[:start], want[:start], strict=True):
            if row.photo_url != photo_url:
                self._edit_media(row, photo_url, None)
        tail = old[start:]
        bodies = self._fetch_all(want[start:])
        if bodies is None:  # delete nothing; retried next cycle
            for row, photo_url in zip(tail, want[start:], strict=False):
                if row.photo_url != photo_url:
                    self._edit_media(row, photo_url, None)
            return
        dest, reply_to = self._destination(kind, target, rows, reply_in_chat=True)
        survivors = len(tail)
        for i in range(len(tail) - 1, -1, -1):
            if not self._delete_keeping_map(tail[i]):
                survivors = i + 1
                break
            survivors = i
        for i in range(survivors):
            if tail[i].photo_url != want[start + i]:
                self._edit_media(tail[i], want[start + i], None, bodies[i])
        self._send_extras(
            key, dest, reply_to, want[start + survivors:], bodies[survivors:],
            base=start + survivors,
        )

    def _fetch_all(self, urls: Iterable[str]) -> list[bytes] | None:
        """Download every photo; None when one fails (skipping it would shift the slots)."""
        bodies = [self._fetch_photo(u) for u in urls]
        return None if any(b is None for b in bodies) else [b for b in bodies if b is not None]

    def _destination(
        self, kind: str, target: CommentTarget | None, rows: list[SentMessage], *, reply_in_chat: bool
    ) -> tuple[int | str, int | None]:
        """Where new messages of a post go: (chat, message to reply to)."""
        post = [r for r in rows if r.role in ("album", "header")]
        if target is not None and kind != "text":
            ids = tuple(r.message_id for r in post if r.chat_id == target.channel_id)
            return target.discussion_id, self._find_forward(target, ids)
        chat = post[0].chat_id if post else rows[0].chat_id
        return chat, (post[0].message_id if post and reply_in_chat else None)

    def _send_extras(
        self, key: PostKey, dest: int | str, reply_to: int | None,
        urls: tuple[str, ...], bodies: list[bytes], base: int,
    ) -> None:
        for start in range(0, len(urls), ALBUM_LIMIT):
            group = list(zip(urls[start:start + ALBUM_LIMIT],
                             bodies[start:start + ALBUM_LIMIT], strict=True))
            data = {"chat_id": str(dest)}
            if reply_to is not None:
                data["reply_parameters"] = json.dumps({"message_id": reply_to})
            if len(group) == 1:
                resp = self._call("sendPhoto", data=data,
                                  files={"photo": ("photo.jpg", group[0][1], "image/jpeg")})
            else:
                data["media"] = json.dumps([
                    {"type": "photo", "media": f"attach://photo{i}.jpg"} for i in range(len(group))
                ])
                resp = self._call("sendMediaGroup", data=data, files={
                    f"photo{i}.jpg": (f"photo{i}.jpg", body, "image/jpeg")
                    for i, (_, body) in enumerate(group)
                })
            sent = self._sent_messages(resp, dest)
            self._store.add_messages(key, [
                SentMessage(c, m, "extra", base + start + i, group[i][0], None)
                for i, (c, m) in enumerate(sent[: len(group)])
            ])


_ENTITY_KEYS = {"text": "entities", "caption": "caption_entities"}


def buttons_text(post: Post) -> str:
    """The text of a Post's button message: the Post's title (the first line of its caption),
    padded to `BUTTONS_MIN_WIDTH` so the buttons below it keep their labels."""
    title = post.caption.split("\n", 1)[0].strip()
    if not plain(title).strip():
        title = BUTTONS_FALLBACK_TEXT
    title = cut_utf16(title, MESSAGE_LIMIT)
    short = BUTTONS_MIN_WIDTH - len(plain(title))
    return title + " " + BUTTONS_PAD * short if short > 0 else title


def _with_formatting(payload: dict[str, object]) -> dict[str, object]:
    """The payload with formatting markers (bold, strikethrough) in its text or caption (and the
    captions of its media) turned into entities; unchanged when there are none."""
    out = dict(payload)
    for key, entity_key in _ENTITY_KEYS.items():
        value = out.get(key)
        if isinstance(value, str) and has_markers(value):
            out[key], found = entities(value)
            if found:
                out[entity_key] = found
    media = out.get("media")
    if isinstance(media, list):
        out["media"] = [_with_formatting(m) if isinstance(m, dict) else m for m in media]
    elif isinstance(media, dict):
        out["media"] = _with_formatting(media)
    return out


def _with_formatting_data(data: dict[str, str]) -> dict[str, str]:
    """`_with_formatting` for a multipart request: its `media` is JSON (where a marker is escaped),
    its entities are JSON too."""
    out = dict(data)
    if "media" in out:
        media = json.loads(out["media"])
        formatted = _with_formatting({"media": media})["media"]
        if formatted != media:
            out["media"] = json.dumps(formatted)
    if has_markers(out.get("caption", "")):
        caption, found = entities(out["caption"])
        out["caption"] = caption
        if found:
            out["caption_entities"] = json.dumps(found)
    return out


def _is_reaction(reaction: object, emoji: str) -> bool:
    if not isinstance(reaction, dict) or reaction.get("type") != "emoji":
        return False
    return str(reaction.get("emoji", "")).replace("\ufe0f", "") == emoji


def _is_heart(reaction: object) -> bool:
    return _is_reaction(reaction, HEART)


def is_missing_message(exc: TelegramError) -> bool:
    """Telegram says a message it was asked to edit, delete or reply to does not exist (any
    "message ... not found" 400, not "chat not found")."""
    text = _description(exc)
    return exc.status_code == 400 and "message" in text and "not found" in text


def _description(exc: TelegramError) -> str:
    return exc.description.lower()


def _is_access_error(exc: TelegramError) -> bool:
    text = exc.description.lower()
    return exc.status_code == 403 or "not a member" in text or "not enough rights" in text
