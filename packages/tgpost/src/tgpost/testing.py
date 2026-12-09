"""Test doubles for code that talks to Telegram: a fake Bot API behind an httpx mock transport,
and a fake clock. Importable by the tests of every package that posts through tgpost."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from email import message_from_bytes
from typing import Any, cast

import httpx

TOKEN = "123:TESTTOKEN"

_QUERY_METHODS = (
    "getChat", "getUpdates", "getMe", "getWebhookInfo", "getChatMember", "sendChatAction",
)


@dataclass
class TgRequest:
    method: str
    json: dict[str, Any] | None = None
    fields: dict[str, str] = field(default_factory=dict)
    files: dict[str, bytes] = field(default_factory=dict)
    result_id: int | None = None  # the message id the fake gave a sent message

    @property
    def text(self) -> str:
        assert self.json is not None
        return str(self.json["text"])

    @property
    def chat_id(self) -> Any:
        if self.json is not None:
            return self.json["chat_id"]
        return self.fields["chat_id"]

    @property
    def media(self) -> list[dict[str, Any]]:
        parsed: list[dict[str, Any]] = json.loads(self.fields["media"])
        return parsed


def _parse_multipart(req: httpx.Request) -> tuple[dict[str, str], dict[str, bytes]]:
    raw = b"Content-Type: " + req.headers["content-type"].encode() + b"\r\n\r\n" + req.content
    msg = message_from_bytes(raw)
    fields: dict[str, str] = {}
    files: dict[str, bytes] = {}
    parts: list[Any] = msg.get_payload()  # type: ignore[assignment]
    for part in parts:
        name = part.get_param("name", header="content-disposition")
        payload: bytes = part.get_payload(decode=True)
        if part.get_filename():
            files[str(name)] = payload
        else:
            fields[str(name)] = payload.decode()
    return fields, files


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeTelegram:
    """A Bot API that records what is sent and answers like Telegram would.

    `client` is an httpx client wired to it; `download` is a photo downloader for the Poster
    (the bytes name the URL; URLs in `photo_failures` raise). Subclasses add more hosts by
    overriding `_handle`.
    """

    def __init__(self, token: str = TOKEN) -> None:
        self.token = token
        self.tg: list[TgRequest] = []
        self.tg_script: Callable[[TgRequest, int], httpx.Response | None] = lambda r, n: None
        self.tg_calls = 0
        self.image_requests: list[str] = []
        self.photo_failures: set[str] = set()
        # --- channels with a linked discussion group (comments mode) ---
        self.clock: FakeClock | None = None  # a long poll without updates advances it
        self.chats: dict[int | str, dict[str, Any]] = {}  # getChat answers; default: private
        self.chat_errors: dict[int | str, tuple[int, str]] = {}  # getChat failures
        self.channels: dict[int, int] = {}  # channel id -> linked discussion chat id
        self.forward_delay_polls = 0  # that many getUpdates calls return nothing first
        self.forwards: dict[tuple[int, int], int] = {}  # (channel, post id) -> forward id
        self.queries: list[TgRequest] = []  # getChat / getUpdates / ... requests (not in `sent`)
        # --- startup validation (getMe, getWebhookInfo, getChatMember, sendChatAction) ---
        self.reject_other_tokens = False  # answer 401 to a token other than `token`
        self.bot_id = 4242
        self.can_read_all_group_messages = False  # getMe: the bot's privacy mode is on
        self.webhook_url = ""
        # getChatMember answers; default: administrator (a channel: with post rights)
        self.members: dict[int | str, dict[str, Any]] = {}
        # getChatMember about a user other than the bot: (chat, user) -> member; default "left"
        self.chat_members: dict[tuple[int | str, int], dict[str, Any]] = {}
        self.action_errors: dict[int | str, tuple[int, str]] = {}  # sendChatAction failures
        self.left: list[int | str] = []  # chats the bot left (leaveChat)
        self.file_names: dict[str, str] = {}  # file id -> file name
        self.files: dict[str, bytes] = {}  # file id -> content, served by getFile and the file host
        self.last_offset = 0
        self._polls = 0
        self._next_id: dict[int, int] = {}
        self._updates: list[tuple[int, dict[str, Any]]] = []  # (visible from poll no., update)
        self._update_id = 100
        self.client = httpx.Client(
            transport=httpx.MockTransport(self._handle), follow_redirects=True
        )

    def download(self, url: str) -> bytes:
        self.image_requests.append(url)
        if url in self.photo_failures:
            raise httpx.ConnectError("photo unavailable")
        return b"\xff\xd8JPEG:" + url.encode()

    @property
    def sent(self) -> list[TgRequest]:
        return self.tg

    def waits(self) -> list[TgRequest]:
        """getUpdates long polls (waiting for a forward); the start-of-cycle drain has timeout 0."""
        return [q for q in self.queries
                if q.method == "getUpdates" and q.json is not None and q.json["timeout"] > 0]

    def nothing_sent(self) -> bool:
        """No message was sent or edited; reading updates (getUpdates) is allowed."""
        return not self.tg and all(q.method == "getUpdates" for q in self.queries)

    def add_channel(
        self, channel_id: int, discussion_id: int, *, title: str | None = None,
        discussion_title: str | None = None, username: str | None = None,
    ) -> None:
        self.channels[channel_id] = discussion_id
        self.chats[channel_id] = {
            "id": channel_id, "type": "channel", "linked_chat_id": discussion_id,
        }
        self.chats[discussion_id] = {  # Telegram tells a discussion group its channel too
            "id": discussion_id, "type": "supergroup", "linked_chat_id": channel_id}
        if title is not None:
            self.chats[channel_id]["title"] = title
        if username is not None:
            self.chats[channel_id]["username"] = username
        if discussion_title is not None:
            self.chats[discussion_id]["title"] = discussion_title

    def my_chat_member(
        self, chat: int, status: str, *, old_status: str = "left", user: int = 7, **rights: Any
    ) -> None:
        """The bot's own membership in `chat` changes to `status` (with `rights`, e.g.
        `can_post_messages=True`): getChatMember answers that from now on, and a
        `my_chat_member` update is queued, like Telegram does when the bot is added to a chat,
        removed from it or its rights change. The chat must be in `chats` (see `add_channel`)
        or it is taken for a supergroup."""
        info = self.chats.setdefault(chat, {"id": chat, "type": "supergroup"})
        member = {"status": status, **rights}
        self.members[chat] = member
        self.queue_update({"my_chat_member": {
            "chat": {k: v for k, v in info.items() if k != "linked_chat_id"},
            "from": {"id": user},
            "old_chat_member": {"user": {"id": self.bot_id}, "status": old_status},
            "new_chat_member": {"user": {"id": self.bot_id}, **member},
        }})

    def queue_update(self, update: dict[str, Any]) -> None:
        """Make an update (e.g. a reaction) visible to the next getUpdates."""
        self._update_id += 1
        self._updates.append((0, {"update_id": self._update_id, **update}))

    def heart(
        self, chat: int, message_id: int, *, on: bool = True, emoji: str = "❤️", user: int = 1
    ) -> None:
        """User `user` adds or removes a heart (group / private chat: message_reaction)."""
        heart = [{"type": "emoji", "emoji": emoji}]
        self.queue_update({"message_reaction": {
            "chat": {"id": chat}, "message_id": message_id, "user": {"id": user},
            "old_reaction": [] if on else heart, "new_reaction": heart if on else [],
        }})

    def heart_count(self, chat: int, message_id: int, count: int, emoji: str = "❤") -> None:
        """Channel (anonymous) reaction totals of one emoji: message_reaction_count."""
        reactions = [{"type": {"type": "emoji", "emoji": emoji}, "total_count": count}] if count else []
        self.queue_update({"message_reaction_count": {
            "chat": {"id": chat}, "message_id": message_id, "reactions": reactions,
        }})

    def message(
        self, chat: int, text: str, *, user: int = 7, document: str | None = None,
        chat_type: str | None = None, title: str | None = None, first_name: str | None = None,
        forward_channel: int | None = None, reply_to: int | None = None,
    ) -> int:
        """A user writes `text` into `chat` (an ordinary `message` update). `document` is the
        file id of an attached file (see `send_file`); `text` then is its caption. `chat_type`
        defaults to a private chat for a positive id, a supergroup for a negative one. `title`
        (groups) or `first_name` (private chats) is how Telegram names the chat.
        `forward_channel`: the message is a post forwarded from that channel (`forward_origin`
        of type "channel", as the current Bot API has it). `reply_to`: the message is a reply to
        that message id. Returns the id of the new message."""
        kind = chat_type or ("private" if chat > 0 else "supergroup")
        chat_info: dict[str, Any] = {"id": chat, "type": kind}
        if title is not None:
            chat_info["title"] = title
        if first_name is not None:
            chat_info["first_name"] = first_name
        msg: dict[str, Any] = {
            "message_id": 9000 + self._update_id, "chat": chat_info,
            "from": {"id": user}, "text": text,
        }
        if forward_channel is not None:
            origin = {k: v for k, v in self.chats.get(forward_channel, {}).items()
                      if k != "linked_chat_id"} or {"id": forward_channel, "type": "channel"}
            msg["forward_origin"] = {"type": "channel", "chat": origin, "message_id": 1,
                                     "date": 1700000000}
        if reply_to is not None:
            msg["reply_to_message"] = {
                "message_id": reply_to, "chat": {"id": chat},
                "from": {"id": self.bot_id, "is_bot": True}}
        if document is not None:
            msg["document"] = {"file_id": document, "file_name": self.file_names.get(document)}
            msg["caption"] = msg.pop("text")
        self.queue_update({"message": msg})
        return int(msg["message_id"])

    def send_file(self, file_id: str, name: str, content: str | bytes) -> str:
        """Make a file available to attach to a message (`message(..., document=file_id)`)."""
        self.files[file_id] = content.encode() if isinstance(content, str) else content
        self.file_names[file_id] = name
        return file_id

    def press(
        self, chat: int, data: str, *, user: int = 7, query_id: str = "q1", message_id: int = 8000
    ) -> None:
        """A user presses an inline button with `data` on message `message_id` in `chat`."""
        self.queue_update({"callback_query": {
            "id": query_id, "from": {"id": user}, "data": data,
            "message": {"message_id": message_id, "chat": {"id": chat}},
        }})

    def release_forwards(self) -> None:
        """Make forwards that are still being held back visible to the next getUpdates."""
        self._updates = [(0, u) for _, u in self._updates]

    def _new_id(self, chat: int) -> int:
        self._next_id[chat] = self._next_id.get(chat, 500) + 1
        return self._next_id[chat]

    def _posted(self, chat_id: int | str, count: int) -> list[dict[str, Any]]:
        """Message ids Telegram would assign; a channel post is auto-forwarded (as an update)."""
        chat = int(chat_id)
        messages = [{"message_id": self._new_id(chat), "chat": {"id": chat}} for _ in range(count)]
        linked = self.channels.get(chat)
        if linked is None:
            return messages
        for m in messages:
            fwd = self._new_id(linked)
            self.forwards[(chat, cast(int, m["message_id"]))] = fwd
            self._update_id += 1
            self._updates.append((self._polls + self.forward_delay_polls + 1, {
                "update_id": self._update_id,
                "message": {
                    "message_id": fwd, "chat": {"id": linked, "type": "supergroup"},
                    "is_automatic_forward": True,
                    "forward_origin": {"type": "channel", "message_id": m["message_id"],
                                       "chat": {"id": chat, "type": "channel"}, "date": 1},
                },
            }))
        return messages

    @property
    def unconfirmed_updates(self) -> int:
        """Queued updates the bot has not confirmed with a later `getUpdates` offset yet; one
        left over when a bot stops is delivered again to the next one."""
        return len(self._updates)

    def _get_updates(self, rec: TgRequest) -> httpx.Response:
        assert rec.json is not None
        self._polls += 1
        offset = rec.json.get("offset", 0)
        self.last_offset = offset
        self._updates = [(v, u) for v, u in self._updates if u["update_id"] >= offset]  # confirmed
        ready = [u for v, u in self._updates if v <= self._polls][: rec.json.get("limit", 100)]
        if not ready and self.clock is not None:
            self.clock.advance(rec.json["timeout"])  # the long poll blocks until it times out
        return httpx.Response(200, json={"ok": True, "result": ready})

    def _handle(self, req: httpx.Request) -> httpx.Response:
        assert req.url.host == "api.telegram.org", req.url.host
        prefix = f"/file/bot{self.token}/files/"
        if req.url.path.startswith(prefix):  # the file host
            return httpx.Response(200, content=self.files[req.url.path[len(prefix):]])
        return self._telegram(req)

    def _telegram(self, req: httpx.Request) -> httpx.Response:
        if self.reject_other_tokens and not req.url.path.startswith(f"/bot{self.token}/"):
            self.tg_calls += 1
            return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})
        assert req.url.path.startswith(f"/bot{self.token}/")
        method = req.url.path.rsplit("/", 1)[1]
        if req.headers["content-type"].startswith("multipart/"):
            fields, files = _parse_multipart(req)
            rec = TgRequest(method, None, fields, files)
        else:
            rec = TgRequest(method, json.loads(req.content))
        self.tg_calls += 1
        scripted = self.tg_script(rec, self.tg_calls)
        if scripted is not None:
            return scripted
        if method == "getFile":
            assert rec.json is not None
            file_id = rec.json["file_id"]
            self.queries.append(rec)
            return httpx.Response(200, json={"ok": True, "result": {
                "file_id": file_id, "file_path": f"files/{file_id}",
                "file_size": len(self.files[file_id])}})
        if method in _QUERY_METHODS:
            self.queries.append(rec)
            if method == "getUpdates":
                return self._get_updates(rec)
            assert rec.json is not None
            if method == "getMe":
                return httpx.Response(200, json={"ok": True, "result": {
                    "id": self.bot_id, "is_bot": True, "username": "ka_test_bot",
                    "can_read_all_group_messages": self.can_read_all_group_messages,
                }})
            if method == "getWebhookInfo":
                return httpx.Response(200, json={"ok": True, "result": {
                    "url": self.webhook_url, "pending_update_count": 0,
                }})
            chat_id = rec.json["chat_id"]
            if method == "getChatMember":
                if rec.json["user_id"] != self.bot_id:
                    user = rec.json["user_id"]
                    return httpx.Response(200, json={"ok": True, "result": {
                        "user": {"id": user},
                        **self.chat_members.get((chat_id, user), {"status": "left"})}})
                chat_type = self.chats.get(chat_id, {}).get("type", "private")
                member = self.members.get(chat_id) or (
                    {"status": "administrator", "can_post_messages": True,
                     "can_edit_messages": True, "can_delete_messages": True}
                    if chat_type == "channel" else {"status": "administrator"}
                )
                return httpx.Response(200, json={"ok": True, "result": {
                    "user": {"id": self.bot_id}, **member}})
            if method == "sendChatAction":
                assert rec.json["action"] == "typing"
                if chat_id in self.action_errors:
                    code, text = self.action_errors[chat_id]
                    return httpx.Response(code, json={"ok": False, "description": text})
                return httpx.Response(200, json={"ok": True, "result": True})
            if chat_id in self.chat_errors:
                code, text = self.chat_errors[chat_id]
                return httpx.Response(code, json={"ok": False, "description": text})
            if isinstance(chat_id, str) and chat_id.startswith("@"):  # a public chat by name
                chat_id = next((c for c, info in self.chats.items() if str(
                    info.get("username", "")).lower() == chat_id[1:].lower()), chat_id)
                if isinstance(chat_id, str):
                    return httpx.Response(400, json={
                        "ok": False, "description": "Bad Request: chat not found"})
            chat = self.chats.get(chat_id, {"id": chat_id, "type": "private"})
            return httpx.Response(200, json={"ok": True, "result": chat})
        self.tg.append(rec)
        if method == "sendMediaGroup":
            result: Any = self._posted(rec.chat_id, len(rec.media))
        elif method in ("sendMessage", "sendPhoto", "sendDocument"):
            result = self._posted(rec.chat_id, 1)[0]
            rec.result_id = result["message_id"]
        elif method == "deleteMessages":
            result = True
        elif method == "leaveChat":
            assert rec.json is not None
            chat_id = rec.json["chat_id"]
            self.left.append(chat_id)
            self.my_chat_member(chat_id, "left", old_status="administrator", user=self.bot_id)
            result = True
        else:
            result = {}
        return httpx.Response(200, json={"ok": True, "result": result})


def deleted_messages(requests: list[TgRequest]) -> list[tuple[Any, int]]:
    """(chat id, message id) of every message the recorded requests deleted, one by one
    (`deleteMessage`) or in batches (`deleteMessages`), in order."""
    out: list[tuple[Any, int]] = []
    for r in requests:
        if r.method == "deleteMessage" and r.json:
            out.append((r.json["chat_id"], int(r.json["message_id"])))
        elif r.method == "deleteMessages" and r.json:
            out.extend((r.json["chat_id"], int(m)) for m in r.json["message_ids"])
    return out
