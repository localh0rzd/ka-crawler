"""The button message before each Post (🗑 Löschen / ❤ Merken): sending, the discussion forward,
who may press, what the buttons do and how the label follows the Hearted state."""

from __future__ import annotations

from typing import Any

import pytest

from tgpost import Post, PostKey, Poster, PostStore, copy_key
from tgpost.testing import TOKEN, FakeClock, FakeTelegram, TgRequest, deleted_messages

from .conftest import SOURCE

CHAT, CHANNEL, GROUP = 111, -1001, -1002
OTHER_CHAT = 222  # another Watch's chat: an item is posted once per chat
ADMIN_USER = 99  # a private Admin chat: its id is the user's id
A = PostKey(SOURCE, "a", "1")
B = PostKey(SOURCE, "b", "1")


def post(n: int = 1) -> Post:
    return Post(tuple(f"https://img.example/p{i}" for i in range(n)), "Title", "body", "https://x/1")


class Env:
    def __init__(self, tg: FakeTelegram, clock: FakeClock, store: PostStore) -> None:
        self.tg, self.store = tg, store
        self.hearted: list[tuple[PostKey, bool]] = []
        self.dismissed: list[PostKey] = []
        self.updates: list[dict[str, Any]] = []
        self.admin: int | None = ADMIN_USER
        self.poster = Poster(
            tg.client, TOKEN, clock.sleep, clock, store, download=tg.download,
            on_hearted=lambda key, on: self.hearted.append((key, on)),
            on_update=self.updates.append, on_dismissed=self.dismissed.append,
            admin_chat=lambda: self.admin,
        )

    def button(self, key: PostKey = A) -> Any:
        return next(r for r in self.store.messages(key) if r.role == "buttons")

    def press(self, data: str, *, user: int = ADMIN_USER, key: PostKey = A, query_id: str = "q1") -> None:
        row = self.button(key)
        self.tg.press(row.chat_id, data, user=user, query_id=query_id, message_id=row.message_id)
        self.poster.poll_reactions()

    def requests(self, method: str) -> list[TgRequest]:
        return [r for r in self.tg.sent if r.method == method]

    def answers(self) -> list[dict[str, Any]]:
        return [r.json for r in self.requests("answerCallbackQuery") if r.json is not None]

    def labels(self) -> list[str]:
        return [r.json["reply_markup"]["inline_keyboard"][0][1]["text"]
                for r in self.requests("editMessageReplyMarkup") if r.json is not None]


@pytest.fixture
def env(tg: FakeTelegram, clock: FakeClock, store: PostStore) -> Env:
    return Env(tg, clock, store)


def test_the_button_message_shows_the_title_before_the_post_and_alone_notifies(env: Env):
    env.poster.send_post(CHAT, A, Post(("https://img.example/p0", "https://img.example/p1"),
                                       "Rennrad Canyon Ultimate CF SLX 8 Di2 2023\n1.200 €", "body",
                                       "https://x/1"))
    sends = [r for r in env.tg.sent if r.method in ("sendMediaGroup", "sendMessage")]
    assert [r.method for r in sends] == ["sendMessage", "sendMediaGroup", "sendMessage"]
    first = sends[0]
    assert first.chat_id == CHAT and first.text == "Rennrad Canyon Ultimate CF SLX 8 Di2 2023"
    assert "disable_notification" not in (first.json or {})  # the notification names the offer
    assert first.json["reply_markup"] == {"inline_keyboard": [[  # type: ignore[index]
        {"text": "🗑 Löschen", "callback_data": "post:del"},
        {"text": "❤ Merken", "callback_data": "post:heart"}]]}
    row = env.button()
    assert (row.chat_id, row.message_id, row.pos) == (CHAT, first.result_id, 0)
    assert row.text == first.text
    assert sends[1].fields["disable_notification"] == "true"  # the Post itself is silent
    assert sends[2].json["disable_notification"] is True  # type: ignore[index]


def test_a_short_title_is_padded_so_the_labels_fit(env: Env):
    env.poster.send_post(CHAT, A, post())
    text = env.button().text or ""
    assert text.startswith("Title ") and text.strip() != "Title"
    # wider than both labels: a short text makes a narrow bubble that cuts the labels off
    assert len(text) >= 32 and set(text[len("Title "):]) == {"\u2800"}


def test_a_post_without_a_title_has_a_fallback_text(env: Env):
    env.poster.send_post(CHAT, A, Post((), "", "body", "https://x/1"))
    assert (env.button().text or "").startswith("Angebot ")


def test_without_buttons_the_post_notifies(env: Env):
    env.admin = None
    env.poster.send_post(CHAT, A, post())
    assert all("disable_notification" not in r.fields and "disable_notification" not in (r.json or {})
               for r in env.tg.sent if r.method in ("sendMediaGroup", "sendMessage"))


def test_a_text_post_gets_its_buttons_before_the_first_chunk(env: Env):
    env.poster.send_post(CHAT, A, Post((), "Title", "x" * 5000, "https://x/1"))
    texts = [r for r in env.tg.sent if r.method == "sendMessage"]
    assert len(texts) >= 3
    assert texts[0].json["reply_markup"]  # type: ignore[index]
    assert all("reply_markup" not in (r.json or {}) for r in texts[1:])
    assert all((r.json or {})["disable_notification"] is True for r in texts[1:])


def test_a_resumed_post_gets_no_second_button_message(env: Env):
    import httpx
    env.tg.tg_script = lambda r, n: (httpx.Response(500, json={"ok": False, "description": "x"})
                                     if r.method == "sendMediaGroup" else None)
    with pytest.raises(Exception):
        env.poster.send_post(CHAT, A, post())
    env.tg.tg_script = lambda r, n: None
    env.poster.send_post(CHAT, A, post())
    assert sum(1 for r in env.tg.sent if "reply_markup" in (r.json or {})) == 1
    assert [r.role for r in env.store.messages(A)].count("buttons") == 1
    assert env.store.is_posted(A)


def test_another_watchs_post_of_the_item_in_the_same_chat_is_not_sent(env: Env):
    env.poster.send_post(CHAT, A, post())
    n = len(env.tg.sent)
    env.poster.send_post(CHAT, B, post())
    assert len(env.tg.sent) == n and env.store.messages(B) == []
    env.poster.send_post(OTHER_CHAT, B, post())  # another chat: posted there
    assert env.store.is_posted(B)


def test_a_copy_gets_no_buttons(env: Env):
    env.poster.send_post(CHAT, copy_key(SOURCE, "1", CHAT), post())
    assert not any(r.method == "sendMessage" and "reply_markup" in (r.json or {})
                   for r in env.tg.sent)


def test_without_an_admin_chat_there_are_no_buttons(env: Env):
    env.admin = None
    env.poster.send_post(CHAT, A, post())
    assert not any("reply_markup" in (r.json or {}) for r in env.tg.sent)


def test_a_post_already_sent_gets_no_buttons_when_sent_again(env: Env):
    env.poster.send_post(CHAT, A, post())
    n = len(env.tg.sent)
    env.poster.send_post(CHAT, A, post())
    assert len(env.tg.sent) == n and len(env.store.messages(A)) == 3


def test_the_button_label_starts_as_gemerkt_when_the_item_is_hearted_already(env: Env):
    env.poster.send_post(CHAT, A, post())
    album = next(r for r in env.store.messages(A) if r.role == "album")
    env.tg.heart(CHAT, album.message_id)
    env.poster.poll_reactions()
    env.poster.send_post(OTHER_CHAT, B, post())
    sent = [r for r in env.requests("sendMessage") if "reply_markup" in (r.json or {})][-1]
    assert sent.json["reply_markup"]["inline_keyboard"][0][1]["text"] == "❤ Gemerkt"  # type: ignore[index]


# ---- comments mode ----------------------------------------------------------------------------
def test_in_comments_mode_the_buttons_precede_the_channel_post_and_their_forward_is_deleted(
    env: Env,
):
    env.tg.add_channel(CHANNEL, GROUP)
    env.poster.discover([CHANNEL])
    env.poster.send_post(CHANNEL, A, post())
    env.poster.poll_reactions()
    rows = env.store.messages(A)
    album = next(r for r in rows if r.role == "album")
    button = next(r for r in rows if r.role == "buttons")
    assert button.chat_id == CHANNEL
    where = [r.chat_id for r in env.requests("sendMessage")]
    assert where == [CHANNEL, GROUP]  # the buttons come before the channel post, then the comments
    kb = next(r for r in env.requests("sendMessage") if "reply_markup" in (r.json or {}))
    assert kb.chat_id == CHANNEL
    desc = next(r for r in env.requests("sendMessage") if "reply_markup" not in (r.json or {}))
    assert desc.chat_id == GROUP  # the description comment is unaffected
    button_forward = env.tg.forwards[(CHANNEL, button.message_id)]
    main_forward = env.tg.forwards[(CHANNEL, album.message_id)]
    assert set(deleted_messages(env.tg.sent)) == {(GROUP, button_forward)}
    assert env.store.get_forward(CHANNEL, button.message_id) is None
    assert env.store.get_forward(CHANNEL, album.message_id) == (GROUP, main_forward)


def test_a_failing_forward_deletion_is_logged_not_raised(
    env: Env, caplog: pytest.LogCaptureFixture
):
    import httpx
    env.tg.add_channel(CHANNEL, GROUP)
    env.poster.discover([CHANNEL])
    env.tg.tg_script = lambda r, n: (httpx.Response(400, json={
        "ok": False, "description": "Bad Request: not enough rights"})
        if r.method in ("deleteMessage", "deleteMessages") else None)
    with caplog.at_level("WARNING"):  # the forward is seen while the Post waits for its own
        env.poster.send_post(CHANNEL, A, post())
        env.poster.poll_reactions()
    assert "could not delete" in caplog.text


# ---- callbacks ---------------------------------------------------------------------------------
def test_the_trash_button_of_an_admin_dismisses_and_the_source_deletes_the_whole_post(env: Env):
    env.tg.add_channel(CHANNEL, GROUP)
    env.poster.discover([CHANNEL])
    env.poster.send_post(CHANNEL, A, post())
    env.poster.poll_reactions()
    rows = env.store.messages(A)
    env.press("post:del")
    assert env.dismissed == [A] and env.store.is_dismissed(A)
    assert env.answers() == [{"callback_query_id": "q1", "text": "Gelöscht"}]
    assert env.updates == []  # the Admin chat menu never sees it
    env.poster.end_dismissed(SOURCE)
    gone = set(deleted_messages(env.tg.sent))
    assert {(r.chat_id, r.message_id) for r in rows} <= gone
    assert env.store.messages(A) == []


def test_a_user_who_is_not_an_admin_is_refused_and_nothing_changes(env: Env):
    env.poster.send_post(CHAT, A, post())
    env.press("post:del", user=5)
    env.press("post:heart", user=5, query_id="q2")
    assert env.answers() == [
        {"callback_query_id": "q1", "text": "Nicht erlaubt", "show_alert": True},
        {"callback_query_id": "q2", "text": "Nicht erlaubt", "show_alert": True}]
    assert not env.store.is_dismissed(A) and env.hearted == [] and env.dismissed == []
    assert env.requests("editMessageReplyMarkup") == []


def test_with_a_group_as_admin_chat_its_members_may_press_and_others_not(env: Env):
    env.admin = -777
    env.poster.send_post(CHAT, A, post())
    env.tg.chat_members[(-777, 5)] = {"status": "member"}
    env.tg.chat_members[(-777, 6)] = {"status": "left"}
    env.press("post:del", user=6)
    assert env.answers()[-1]["text"] == "Nicht erlaubt" and not env.store.is_dismissed(A)
    env.press("post:del", user=5, query_id="q2")
    assert env.store.is_dismissed(A)
    asked = [r.json["user_id"] for r in env.tg.queries  # type: ignore[index]
             if r.method == "getChatMember" and r.json["chat_id"] == -777]  # type: ignore[index]
    assert asked == [6, 5]


def test_a_membership_answer_is_remembered_for_a_while(env: Env, clock: FakeClock):
    env.admin = -777
    env.poster.send_post(CHAT, A, post())
    env.tg.chat_members[(-777, 5)] = {"status": "administrator"}

    def asked() -> int:
        return len([r for r in env.tg.queries if r.method == "getChatMember"
                    and r.json and r.json["chat_id"] == -777])

    env.press("post:heart", user=5)
    env.press("post:heart", user=5, query_id="q2")
    assert asked() == 1
    clock.advance(3600)
    env.press("post:heart", user=5, query_id="q3")
    assert asked() == 2


def test_the_heart_button_toggles_hearted_and_the_label(env: Env):
    env.poster.send_post(CHAT, A, post())
    env.press("post:heart")
    assert env.hearted == [(A, True)] and env.labels() == ["❤ Gemerkt"]
    assert env.answers()[-1]["callback_query_id"] == "q1"
    assert env.store.is_item_hearted(SOURCE, "1")
    env.press("post:heart", query_id="q2")
    assert env.hearted == [(A, True), (A, False)] and env.labels() == ["❤ Gemerkt", "❤ Merken"]
    assert not env.store.is_item_hearted(SOURCE, "1")
    edit = env.requests("editMessageReplyMarkup")[0].json
    assert edit["message_id"] == env.button().message_id  # type: ignore[index]
    assert edit["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "post:del"  # type: ignore[index]


def test_the_heart_button_takes_off_a_heart_given_by_a_reaction(env: Env):
    env.poster.send_post(CHAT, A, post())
    album = next(r for r in env.store.messages(A) if r.role == "album")
    env.tg.heart(CHAT, album.message_id)
    env.poster.poll_reactions()
    assert env.hearted == [(A, True)] and env.labels() == ["❤ Gemerkt"]  # label follows a reaction
    env.press("post:heart")
    assert env.hearted[-1] == (A, False) and env.labels()[-1] == "❤ Merken"
    assert not env.store.is_item_hearted(SOURCE, "1")


def test_a_heart_count_still_on_the_channel_post_does_not_heart_it_again_until_it_was_zero(
    env: Env,
):
    env.tg.add_channel(CHANNEL, GROUP)
    env.poster.discover([CHANNEL])
    env.poster.send_post(CHANNEL, A, post())
    album = next(r for r in env.store.messages(A) if r.role == "album")
    env.tg.heart_count(CHANNEL, album.message_id, 1)
    env.poster.poll_reactions()
    assert env.hearted == [(A, True)]
    env.press("post:heart")
    assert env.hearted[-1] == (A, False)
    env.tg.heart_count(CHANNEL, album.message_id, 1)  # the reaction is still there
    env.poster.poll_reactions()
    assert env.hearted[-1] == (A, False) and not env.store.is_item_hearted(SOURCE, "1")


def test_a_second_posts_label_follows_the_item(env: Env):
    env.poster.send_post(CHAT, A, post())
    env.poster.send_post(OTHER_CHAT, B, post())
    env.press("post:heart", key=A)
    edited = {r.json["message_id"] for r in env.requests("editMessageReplyMarkup") if r.json}
    assert edited == {env.button(A).message_id, env.button(B).message_id}


def test_a_reaction_on_the_button_message_counts_for_the_post(env: Env):
    env.poster.send_post(CHAT, A, post())
    env.tg.heart(CHAT, env.button().message_id)
    env.poster.poll_reactions()
    assert env.hearted == [(A, True)]


def test_label_edit_failures_are_ignored(env: Env):
    import httpx
    env.poster.send_post(CHAT, A, post())
    env.tg.tg_script = lambda r, n: (httpx.Response(400, json={
        "ok": False, "description": "Bad Request: message is not modified"})
        if r.method == "editMessageReplyMarkup" else None)
    env.press("post:heart")
    assert env.hearted == [(A, True)] and env.answers()[-1]["callback_query_id"] == "q1"


def test_other_callbacks_still_reach_the_owner(env: Env):
    env.poster.send_post(CHAT, A, post())
    env.tg.press(CHAT, "menu:main", user=5)
    env.poster.poll_reactions()
    assert [u["callback_query"]["data"] for u in env.updates] == ["menu:main"]
    assert env.answers() == []


def test_a_button_of_a_post_that_is_gone_is_answered_and_changes_nothing(env: Env):
    env.tg.press(CHAT, "post:del", user=ADMIN_USER, message_id=4242)
    env.poster.poll_reactions()
    assert env.answers()[0]["text"] == "Nicht mehr da" and env.dismissed == []
    assert env.updates == []


# ---- the other walks over a Post's messages ----------------------------------------------------
def test_updating_the_post_leaves_the_button_message_alone(env: Env):
    env.poster.send_post(CHAT, A, post(2))
    button = env.button()
    n = len(env.tg.sent)
    env.poster.update_post(A, CHAT, Post(("https://img.example/p9",), "New", "other body", "https://x/1"), "surplus")
    changed = {r.json["message_id"] for r in env.tg.sent[n:] if r.json and "message_id" in r.json}
    assert button.message_id not in changed
    assert env.button().text == button.text


def test_marking_the_post_gone_deletes_the_button_message(env: Env):
    env.poster.send_post(CHAT, A, post())
    button = env.button()
    env.poster.mark_gone(A, "❌ ")
    assert {m for _, m in deleted_messages(env.tg.sent)} == {button.message_id}
    assert env.store.messages(A) == []


def test_deleting_the_post_deletes_the_button_message(env: Env):
    env.poster.send_post(CHAT, A, post())
    button = env.button()
    env.poster.delete_post(A, "stale")
    assert button.message_id in {m for _, m in deleted_messages(env.tg.sent)}


# ---- review fixes ------------------------------------------------------------------------------
def test_a_press_is_handled_once_even_when_a_retry_sleep_lets_another_poll_run(env: Env):
    import httpx
    env.admin = -5000
    env.tg.chat_members[(-5000, 7)] = {"status": "member"}
    env.poster.send_post(CHAT, A, post())
    nested = [0]

    def sleep(seconds: float) -> None:  # the hub's sleep releases its lock: another poll can run
        if nested[0] == 0:
            nested[0] = 1
            env.poster.poll_reactions()

    env.poster._sleep = sleep
    seen = {"n": 0}

    def script(r: TgRequest, n: int) -> httpx.Response | None:
        if r.method == "getChatMember" and seen["n"] == 0:
            seen["n"] = 1
            return httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 1}})
        return None

    env.tg.tg_script = script
    env.press("post:heart", user=7)
    assert env.hearted == [(A, True)]
    assert len(env.answers()) == 1


def test_later_updates_of_a_batch_that_a_nested_poll_handled_are_not_handled_again(env: Env):
    import httpx
    env.admin = -5000
    env.tg.chat_members[(-5000, 7)] = {"status": "member"}
    other = PostKey(SOURCE, "a", "2")  # another item: its heart is news of its own
    env.poster.send_post(CHAT, A, post())
    env.poster.send_post(CHAT, other, post())
    nested = [0]

    def sleep(seconds: float) -> None:  # the hub's sleep releases its lock: another poll can run
        if nested[0] == 0:
            nested[0] = 1
            env.poster.poll_reactions()

    env.poster._sleep = sleep
    seen = {"n": 0}

    def script(r: TgRequest, n: int) -> httpx.Response | None:
        if r.method == "getChatMember" and seen["n"] == 0:
            seen["n"] = 1
            return httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 1}})
        return None

    env.tg.tg_script = script
    for key, qid in ((A, "q1"), (other, "q2")):  # both in one getUpdates batch
        row = env.button(key)
        env.tg.press(row.chat_id, "post:heart", user=7, query_id=qid, message_id=row.message_id)
    env.poster.poll_reactions()
    assert sorted(env.hearted, key=str) == sorted([(A, True), (other, True)], key=str)  # each once
    assert len(env.answers()) == 2


def drop_content(env: Env, key: PostKey = A) -> None:
    for row in env.store.messages(key):
        if row.role != "buttons":
            env.store.delete_message(row.chat_id, row.message_id)


def test_a_leftover_buttons_row_does_not_make_a_post_posted(env: Env):
    env.poster.send_post(CHAT, A, post())
    assert env.store.is_posted(A)
    drop_content(env)
    assert not env.store.is_posted(A) and env.store.messages(A)  # only the buttons row is left


def test_update_and_reply_ignore_a_post_that_only_has_its_buttons_row(env: Env):
    env.poster.send_post(CHAT, A, post())
    drop_content(env)
    n = len(env.tg.sent)
    env.poster.update_post(A, CHAT, Post(("https://img.example/p0",), "New", "new body", "u"), "x")
    env.poster.reply_to_post(A, CHAT, "hello")
    assert len(env.tg.sent) == n


def test_when_the_last_content_message_is_found_gone_the_buttons_message_is_deleted_too(env: Env):
    import httpx
    env.poster.send_post(CHAT, A, post())
    button = env.button()
    env.tg.tg_script = lambda r, n: (httpx.Response(400, json={
        "ok": False, "description": "Bad Request: message to edit not found"})
        if r.method.startswith("edit") and r.method != "editMessageReplyMarkup" else None)
    env.poster.update_post(A, CHAT, Post(("https://img.example/p0",), "New", "new body", "u"), "x")
    assert env.store.messages(A) == []
    assert button.message_id in {m for _, m in deleted_messages(env.tg.sent)}


def test_a_button_heart_survives_a_reaction_total_of_zero_on_the_button_message(env: Env):
    env.tg.add_channel(CHANNEL, GROUP)
    env.poster.discover([CHANNEL])
    env.poster.send_post(CHANNEL, A, post())
    env.press("post:heart")
    assert env.hearted == [(A, True)]
    env.tg.heart_count(CHANNEL, env.button().message_id, 0)
    env.poster.poll_reactions()
    assert env.store.is_item_hearted(SOURCE, "1")
    assert all(on for _, on in env.hearted)


def test_a_users_own_reaction_removed_from_the_button_message_keeps_the_button_heart(env: Env):
    env.poster.send_post(CHAT, A, post())
    env.press("post:heart")
    button = env.button().message_id
    env.tg.heart(CHAT, button, user=ADMIN_USER)
    env.tg.heart(CHAT, button, on=False, user=ADMIN_USER)
    env.poster.poll_reactions()
    assert env.store.is_item_hearted(SOURCE, "1")
    assert all(on for _, on in env.hearted)
    env.press("post:heart", query_id="q2")  # the button still un-hearts everything
    assert not env.store.is_item_hearted(SOURCE, "1") and env.hearted[-1] == (A, False)


def dismissed_but_not_deleted(env: Env) -> None:
    """Press 🗑 while Telegram's deletion fails for now: the Post stays, dismissed and pending."""
    import httpx
    env.poster.send_post(CHAT, A, post())
    env.tg.tg_script = lambda r, n: (httpx.Response(500, json={"ok": False, "description": "Internal"})
                                     if r.method.startswith("deleteMessage") else None)
    env.press("post:del")
    env.tg.tg_script = lambda r, n: None
    assert env.store.is_dismissed(A) and env.store.messages(A)


def test_a_heart_press_on_a_dismissed_post_does_nothing_and_says_so(env: Env):
    dismissed_but_not_deleted(env)
    env.press("post:heart", query_id="q2")
    assert env.answers()[-1]["text"] == "Nicht mehr da"
    assert env.hearted == [] and not env.store.is_item_hearted(SOURCE, "1")
    assert env.requests("editMessageReplyMarkup") == []


def test_a_trash_press_on_a_dismissed_post_only_answers(env: Env):
    dismissed_but_not_deleted(env)
    env.press("post:del", query_id="q2")
    assert env.dismissed == [A] and [a["callback_query_id"] for a in env.answers()] == ["q1", "q2"]


def test_the_trash_button_deletes_the_post_at_once_listing_and_buttons_together_in_one_call(env: Env):
    env.tg.add_channel(CHANNEL, GROUP)
    env.poster.discover([CHANNEL])
    env.poster.send_post(CHANNEL, A, post(2))
    env.poster.poll_reactions()
    rows = env.store.messages(A)
    forwards = [env.store.get_forward(r.chat_id, r.message_id) for r in rows]
    assert any(forwards)
    n = len(env.tg.sent)
    env.press("post:del")  # no end_dismissed, no Source: the press itself deletes the Post
    batches = [r for r in env.tg.sent[n:] if r.method.startswith("deleteMessage")]
    assert [r.method for r in batches] == ["deleteMessages", "deleteMessages"]
    assert batches[0].json["chat_id"] == CHANNEL  # type: ignore[index]
    in_channel = [r for r in rows if r.chat_id == CHANNEL]
    assert sorted(batches[0].json["message_ids"]) == sorted(r.message_id for r in in_channel)  # type: ignore[index]
    assert any(r.role == "buttons" for r in in_channel)
    comments = [r.message_id for r in rows if r.chat_id == GROUP]
    assert batches[1].json["chat_id"] == GROUP  # type: ignore[index]
    assert sorted(batches[1].json["message_ids"]) == sorted(
        [f[1] for f in forwards if f] + comments)  # type: ignore[index]
    assert env.store.messages(A) == [] and env.store.pending_dismissals(SOURCE) == []
    assert env.answers()[-1]["text"] == "Gelöscht"


def test_a_refused_batch_deletion_falls_back_to_one_by_one_and_marks_the_undeletable(env: Env):
    import httpx
    env.poster.send_post(CHAT, A, post(2))
    rows = env.store.messages(A)
    stuck = rows[0].message_id

    def script(r: TgRequest, n: int) -> httpx.Response | None:
        if r.method == "deleteMessages":
            return httpx.Response(400, json={"ok": False, "description": "Bad Request: nope"})
        if r.method == "deleteMessage" and r.json["message_id"] == stuck:  # type: ignore[index]
            return httpx.Response(400, json={
                "ok": False, "description": "Bad Request: message can't be deleted for everyone"})
        return None
    env.tg.tg_script = script
    env.press("post:del")
    assert {m for _, m in deleted_messages(env.tg.sent)} == {r.message_id for r in rows} - {stuck}
    assert env.store.messages(A) == []
    assert any(r.method.startswith("editMessage") for r in env.tg.sent)


def test_a_label_edit_that_failed_is_tried_again_at_the_next_change(env: Env):
    import httpx
    env.poster.send_post(CHAT, A, post())
    attempts: list[int] = []

    def script(r: TgRequest, n: int) -> httpx.Response | None:
        if r.method != "editMessageReplyMarkup":
            return None
        attempts.append(1)
        return httpx.Response(400, json={
            "ok": False, "description": "Bad Request: message can't be edited"}
        ) if len(attempts) == 1 else None

    env.tg.tg_script = script
    env.press("post:heart")
    assert len(attempts) == 1 and env.labels() == []  # tried, failed
    album = next(r for r in env.store.messages(A) if r.role == "album")
    env.tg.heart(CHAT, album.message_id)  # another heart: still Hearted, the label is due again
    env.poster.poll_reactions()
    assert len(attempts) == 2 and env.labels() == ["❤ Gemerkt"]


def test_a_label_that_is_not_modified_counts_as_synced_without_a_warning(
    env: Env, caplog: pytest.LogCaptureFixture
):
    import httpx
    env.poster.send_post(CHAT, A, post())
    attempts: list[int] = []

    def script(r: TgRequest, n: int) -> httpx.Response | None:
        if r.method != "editMessageReplyMarkup":
            return None
        attempts.append(1)
        return httpx.Response(400, json={
            "ok": False, "description": "Bad Request: message is not modified"})

    env.tg.tg_script = script
    with caplog.at_level("WARNING"):
        env.press("post:heart")
    assert not [r for r in caplog.records if r.levelname == "WARNING"]
    album = next(r for r in env.store.messages(A) if r.role == "album")
    env.tg.heart(CHAT, album.message_id)
    env.poster.poll_reactions()
    assert len(attempts) == 1  # nothing to do the second time


def test_the_membership_cache_is_per_admin_chat_and_lasts_a_minute(env: Env, clock: FakeClock):
    env.admin = -777
    env.poster.send_post(CHAT, A, post())
    env.tg.chat_members[(-777, 5)] = {"status": "member"}
    env.tg.chat_members[(-888, 5)] = {"status": "left"}

    def asked() -> int:
        return len([r for r in env.tg.queries if r.method == "getChatMember"
                    and r.json and r.json["user_id"] == 5])

    env.press("post:heart", user=5)
    clock.advance(50)
    env.press("post:heart", user=5, query_id="q2")
    assert asked() == 1
    env.admin = -888  # the Admin chat moved: the old answer does not count
    env.press("post:heart", user=5, query_id="q3")
    assert asked() == 2 and env.answers()[-1]["text"] == "Nicht erlaubt"
    env.admin = -777
    clock.advance(70)
    env.press("post:heart", user=5, query_id="q4")
    assert asked() == 3


def test_a_malformed_press_is_still_answered(env: Env):
    env.poster.send_post(CHAT, A, post())
    env.tg.queue_update({"callback_query": {"id": "q9", "from": {"id": ADMIN_USER},
                                            "data": "post:del"}})  # no message
    env.poster.poll_reactions()
    assert env.answers() == [{"callback_query_id": "q9", "text": "Nicht mehr da"}]
    assert not env.store.is_dismissed(A)


def test_a_failing_press_is_answered_and_does_not_raise(
    env: Env, monkeypatch: pytest.MonkeyPatch
):
    import sqlite3
    env.poster.send_post(CHAT, A, post())

    def boom(*args: Any) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(env.store, "button_post", boom)
    env.press("post:heart")
    assert env.answers() == [{"callback_query_id": "q1", "text": "Nicht mehr da"}]


def test_the_trash_button_logs_itself_as_the_cause_not_a_poo(env: Env, caplog: pytest.LogCaptureFixture):
    env.poster.send_post(CHAT, A, post())
    with caplog.at_level("INFO"):
        env.press("post:del")
    assert "🗑 Löschen dismisses the Post" in caplog.text and "💩" not in caplog.text
