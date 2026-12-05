"""Posts sent, updated and removed through the fake Bot API (no listings anywhere)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from tgpost import (
    RESERVED, ChatLookupError, Post, PostKey, Poster, PostStore, SendProgress, TelegramError,
    change_notice, price_change,
)
from tgpost.testing import FakeClock, FakeTelegram

from .conftest import SOURCE

CHAT = 111
CHANNEL, GROUP = -1001, -1002
KEY = PostKey(SOURCE, "w", "1")
GONE = "GONE\n"
STALE = "STALE"
SURPLUS = "-"


def photos(n: int) -> tuple[str, ...]:
    return tuple(f"https://img.example/p{i}" for i in range(n))


def post(n: int = 3, *, caption: str = "Title\nDetail", text: str = "body", link: str = "https://x/1") -> Post:
    return Post(photos(n), caption, text, link)


def methods(tg: FakeTelegram) -> list[str]:
    return [r.method for r in tg.sent]


def body(req: Any) -> dict[str, Any]:
    assert req.json is not None
    return dict(req.json)


def test_a_post_is_sent_as_album_then_body_and_mapped(poster: Poster, tg: FakeTelegram, store: PostStore):
    poster.send_post(CHAT, KEY, post(3))
    assert methods(tg) == ["sendMediaGroup", "sendMessage"]
    media = tg.sent[0].media
    assert len(media) == 3 and media[0]["caption"].startswith("Title")
    assert "https://x/1" in media[0]["caption"]
    rows = store.messages(KEY)
    assert [r.role for r in rows] == ["album", "album", "album", "desc"]
    assert rows[0].photo_url == photos(3)[0]
    assert store.progress(KEY).album_sent and store.progress(KEY).chunks_sent == 1


def test_a_post_without_photos_is_a_text_header(poster: Poster, tg: FakeTelegram, store: PostStore):
    poster.send_post(CHAT, KEY, post(0, text=""))
    assert methods(tg) == ["sendMessage"]
    assert [r.role for r in store.messages(KEY)] == ["header"]
    assert "https://x/1" in body(tg.sent[0])["text"]


def test_a_long_body_is_split_into_chunks(poster: Poster, tg: FakeTelegram, store: PostStore):
    poster.send_post(CHAT, KEY, post(2, text="word " * 2000))
    assert methods(tg).count("sendMessage") >= 3
    assert [r.pos for r in store.messages(KEY) if r.role == "desc"] == list(range(methods(tg).count("sendMessage")))


def test_progress_is_saved_after_each_confirmed_request_and_resumed(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    seen: list[SendProgress] = []
    tg.tg_script = lambda r, n: httpx.Response(400, json={"ok": False, "description": "boom"}) if r.method == "sendMessage" else None
    with pytest.raises(TelegramError):
        poster.send_post(CHAT, KEY, post(3, text="body"), on_progress=seen.append)
    assert seen and seen[-1].album_sent
    assert store.progress(KEY).album_sent and store.progress(KEY).chunks_sent == 0
    tg.tg_script = lambda r, n: None
    n = len(tg.sent)
    poster.send_post(CHAT, KEY, post(3, text="body"))
    assert methods(tg)[n:] == ["sendMessage"]  # the album is not sent again
    assert [r.role for r in store.messages(KEY)].count("album") == 3


def test_comments_mode_posts_to_the_channel_and_the_body_goes_to_the_group(
    poster: Poster, tg: FakeTelegram, clock: FakeClock, store: PostStore
):
    tg.add_channel(CHANNEL, GROUP)
    poster.discover([CHANNEL])
    poster.send_post(CHANNEL, KEY, post(3, text="body"))
    sent = [(str(r.chat_id), r.method) for r in tg.sent]
    assert sent[0] == (str(CHANNEL), "sendMediaGroup")
    assert (str(GROUP), "sendMessage") in sent
    assert store.get_forward(CHANNEL, store.progress(KEY).post_ids[0]) is not None


def test_discover_fails_on_an_unknown_chat(poster: Poster, tg: FakeTelegram):
    tg.chat_errors[5] = (400, "Bad Request: chat not found")
    with pytest.raises(ChatLookupError):
        poster.discover([5])


def test_hearts_are_reported_with_the_post_key(poster: Poster, tg: FakeTelegram, store: PostStore, hearted_log: list):
    poster.send_post(CHAT, KEY, post(3))
    first = store.messages(KEY)[0]
    tg.heart(first.chat_id, first.message_id)
    poster.poll_reactions()
    assert hearted_log == [(KEY, True)] and store.is_hearted(KEY)
    tg.heart(first.chat_id, first.message_id, on=False)
    poster.poll_reactions()
    assert hearted_log[-1] == (KEY, False) and not store.is_hearted(KEY)


def test_a_post_stays_hearted_while_any_user_keeps_a_heart(poster: Poster, tg: FakeTelegram, store: PostStore, hearted_log: list):
    poster.send_post(CHAT, KEY, post(1, text=""))
    m = store.messages(KEY)[0]
    tg.heart(m.chat_id, m.message_id, user=1)
    tg.heart(m.chat_id, m.message_id, user=2)
    tg.heart(m.chat_id, m.message_id, user=1, on=False)
    poster.poll_reactions()
    assert store.is_hearted(KEY) and hearted_log[-1] == (KEY, True)
    tg.heart(m.chat_id, m.message_id, user=2, on=False)
    poster.poll_reactions()
    assert not store.is_hearted(KEY)


def test_channel_reaction_totals_count_as_hearts(poster: Poster, tg: FakeTelegram, store: PostStore):
    tg.add_channel(CHANNEL, GROUP)
    poster.discover([CHANNEL])
    poster.send_post(CHANNEL, KEY, post(2, text=""))
    m = store.messages(KEY)[0]
    tg.heart_count(m.chat_id, m.message_id, 2)
    poster.poll_reactions()
    assert store.is_hearted(KEY)
    tg.heart_count(m.chat_id, m.message_id, 0)
    poster.poll_reactions()
    assert not store.is_hearted(KEY)


def test_unchanged_post_updates_nothing(poster: Poster, tg: FakeTelegram):
    poster.send_post(CHAT, KEY, post(3))
    n = len(tg.sent)
    poster.update_post(KEY, CHAT, post(3), SURPLUS)
    assert len(tg.sent) == n


def test_a_changed_caption_and_body_are_edited_in_place(poster: Poster, tg: FakeTelegram, store: PostStore):
    poster.send_post(CHAT, KEY, post(3))
    before = [m.message_id for m in store.messages(KEY)]
    n = len(tg.sent)
    poster.update_post(KEY, CHAT, post(3, caption="New\nDetail", text="new body"), SURPLUS)
    assert sorted(methods(tg)[n:]) == ["editMessageCaption", "editMessageText"]
    assert [m.message_id for m in store.messages(KEY)] == before
    assert "New" in body(tg.sent[n])["caption" if tg.sent[n].method == "editMessageCaption" else "text"]


def test_a_changed_photo_is_replaced_by_editMessageMedia(poster: Poster, tg: FakeTelegram):
    poster.send_post(CHAT, KEY, post(3))
    n = len(tg.sent)
    poster.update_post(KEY, CHAT, Post(("https://img.example/NEW",) + photos(3)[1:], "Title\nDetail", "body", "https://x/1"), SURPLUS)
    assert "editMessageMedia" in methods(tg)[n:]


def test_extra_photos_are_sent_after_the_post_and_a_removed_one_is_neutralised(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    poster.send_post(CHAT, KEY, post(3))
    n = len(tg.sent)
    poster.update_post(KEY, CHAT, post(4), SURPLUS)
    assert methods(tg)[n:] == ["sendPhoto"]
    assert [m.role for m in store.messages(KEY)].count("extra") == 1
    n = len(tg.sent)
    poster.update_post(KEY, CHAT, post(3), SURPLUS)
    assert methods(tg)[n:] == ["deleteMessage"]
    assert [m for m in store.messages(KEY) if m.role == "extra"] == []


def test_an_undeletable_message_is_edited_to_the_stale_text_and_unmapped(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    poster.send_post(CHAT, KEY, post(3))
    tg.tg_script = lambda r, n: httpx.Response(400, json={"ok": False, "description": "Bad Request: message can't be deleted for everyone"}) if r.method == "deleteMessage" else None
    poster.delete_post(KEY, STALE)
    assert store.messages(KEY) == []  # dropped from the map like a deleted one
    edited = [r for r in tg.sent if r.method.startswith("editMessage")]
    assert edited and all(STALE in json.dumps(body(r)) for r in edited)


def test_delete_post_removes_every_message_and_the_map(poster: Poster, tg: FakeTelegram, store: PostStore):
    poster.send_post(CHAT, KEY, post(3))
    ids = {m.message_id for m in store.messages(KEY)}
    n = len(tg.sent)
    poster.delete_post(KEY, STALE)
    assert {body(r)["message_id"] for r in tg.sent[n:]} == ids
    assert store.messages(KEY) == []


def test_mark_gone_prefixes_the_caption_and_stops_tracking(poster: Poster, tg: FakeTelegram, store: PostStore):
    poster.send_post(CHAT, KEY, post(3))
    n = len(tg.sent)
    poster.mark_gone(KEY, GONE)
    edits = tg.sent[n:]
    assert methods(tg)[n:] == ["editMessageCaption"] and body(edits[0])["caption"].startswith(GONE)
    assert store.messages(KEY) == []


def test_warnings_and_texts_are_plain_messages(poster: Poster, tg: FakeTelegram):
    poster.send_warning(CHAT, "careful")
    poster.send_text(CHAT, "hello")
    assert [body(r)["text"] for r in tg.sent] == ["careful", "hello"]


def test_a_marker_prefixes_the_caption_on_update_and_dropping_it_removes_it(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    poster.send_post(CHAT, KEY, post(1, text=""))
    n = len(tg.sent)
    marked = Post(photos(1), "Title\nDetail", "", "https://x/1", marker="X Marker")
    poster.update_post(KEY, CHAT, marked, SURPLUS)
    assert methods(tg)[n:] == ["editMessageCaption"]
    assert body(tg.sent[n])["caption"] == "X Marker\nTitle\nDetail\nhttps://x/1"
    poster.update_post(KEY, CHAT, post(1, text=""), SURPLUS)
    assert body(tg.sent[-1])["caption"] == "Title\nDetail\nhttps://x/1"


def test_a_marker_prefixes_a_text_header_and_keeps_the_caption_limit(
    poster: Poster, tg: FakeTelegram
):
    poster.send_post(CHAT, KEY, post(0, text=""))
    poster.update_post(KEY, CHAT, Post((), "T" * 1100 + "\nDetail", "", "https://x/1", marker="M"),
                       SURPLUS)
    assert body(tg.sent[-1])["text"].startswith("M\nT")

    poster.send_post(CHAT, PostKey(SOURCE, "w", "2"), post(2, text=""))
    poster.update_post(PostKey(SOURCE, "w", "2"), CHAT,
                       Post(photos(2), "T" * 1100 + "\nDetail", "", "https://x/1", marker="M"),
                       SURPLUS)
    caption = body(tg.sent[-1])["caption"]
    assert len(caption) <= 1024 and caption.startswith("M\nT") and caption.endswith("https://x/1")


def test_reply_to_post_answers_the_first_message_of_the_post(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    poster.send_post(CHAT, KEY, post(2))
    first = store.messages(KEY)[0]
    poster.reply_to_post(KEY, CHAT, "Hello")
    sent = body(tg.sent[-1])
    assert tg.sent[-1].method == "sendMessage" and sent["text"] == "Hello"
    assert sent["reply_parameters"] == {"message_id": first.message_id}


def test_reply_to_post_in_comments_mode_goes_into_the_comment_thread(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    tg.add_channel(CHANNEL, GROUP)
    poster.discover([CHANNEL])
    poster.send_post(CHANNEL, KEY, post(2))
    poster.reply_to_post(KEY, CHANNEL, "Hello")
    last = tg.sent[-1]
    assert str(last.chat_id) == str(GROUP) and body(last)["text"] == "Hello"
    first = store.messages(KEY)[0]
    assert body(last)["reply_parameters"] == {"message_id": tg.forwards[(CHANNEL, first.message_id)]}


def test_reply_to_post_in_channel_replies_to_the_channel_post_in_comments_mode(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    tg.add_channel(CHANNEL, GROUP)
    poster.discover([CHANNEL])
    poster.send_post(CHANNEL, KEY, post(2))
    poster.reply_to_post(KEY, CHANNEL, "Hello", in_channel=True)
    last = tg.sent[-1]
    first = store.messages(KEY)[0]
    assert str(last.chat_id) == str(CHANNEL) and body(last)["text"] == "Hello"
    assert body(last)["reply_parameters"] == {"message_id": first.message_id}


def test_change_notice_opens_with_the_title_and_lists_each_change():
    assert change_notice("Fahrrad", [price_change("50 €", "40 €"), RESERVED]) == (
        f"Fahrrad\n💶 50 € → 40 €\n{RESERVED}")


def test_reply_to_an_untracked_post_does_nothing(poster: Poster, tg: FakeTelegram):
    poster.reply_to_post(KEY, CHAT, "Hello")
    assert tg.sent == []


def test_mark_gone_can_replace_an_earlier_marker(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    poster.send_post(CHAT, KEY, post(1, text=""))
    poster.update_post(KEY, CHAT, Post(photos(1), "Title\nDetail", "", "https://x/1", marker="OLD"),
                       SURPLUS)
    poster.mark_gone(KEY, "NEW\n", replaces="OLD\n")
    assert body(tg.sent[-1])["caption"].startswith("NEW\nTitle")


def test_messages_and_button_presses_are_handed_to_on_update_and_confirmed(
    tg: FakeTelegram, store: PostStore, clock: FakeClock
):
    seen: list[dict[str, Any]] = []
    p = Poster(tg.client, tg.token, clock.sleep, clock, store, tg.download, on_update=seen.append)
    tg.message(CHAT, "/list")
    tg.press(CHAT, "show:x")
    p.poll_reactions()
    assert [("message" in u, "callback_query" in u) for u in seen] == [(True, False), (False, True)]
    p.poll_reactions()
    assert tg.last_offset > 100 and len(seen) == 2  # confirmed, not redelivered


def test_automatic_forwards_are_not_handed_to_on_update(tg: FakeTelegram, store: PostStore, clock: FakeClock):
    seen: list[dict[str, Any]] = []
    p = Poster(tg.client, tg.token, clock.sleep, clock, store, tg.download, on_update=seen.append)
    tg.add_channel(CHANNEL, GROUP)
    p.discover([CHANNEL])
    p.send_post(CHANNEL, KEY, post(1))
    assert seen == []


def test_an_update_whose_handler_fails_is_not_confirmed(tg: FakeTelegram, store: PostStore, clock: FakeClock):
    calls: list[int] = []

    def on_update(update: dict[str, Any]) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise OSError("queue full")

    p = Poster(tg.client, tg.token, clock.sleep, clock, store, tg.download, on_update=on_update)
    tg.message(CHAT, "/list")
    with pytest.raises(OSError):
        p.poll_reactions()
    p.poll_reactions()  # redelivered
    assert len(calls) == 2


def test_the_poster_sends_messages_with_buttons_documents_and_answers_callbacks(
    poster: Poster, tg: FakeTelegram
):
    markup = {"inline_keyboard": [[{"text": "A", "callback_data": "a"}]]}
    poster.send_message(CHAT, "<b>x</b>", parse_mode="HTML", reply_markup=markup)
    poster.send_document(CHAT, "e.yaml", b"a: 1\n", caption="cap")
    poster.answer_callback("q9", "done")
    msg, doc, ans = tg.sent
    assert body(msg) == {
        "chat_id": CHAT, "text": "<b>x</b>", "parse_mode": "HTML", "reply_markup": markup,
        "link_preview_options": {"is_disabled": True},
    }
    assert doc.method == "sendDocument" and doc.files == {"document": b"a: 1\n"}
    assert doc.fields["caption"] == "cap" and doc.chat_id == str(CHAT)
    assert ans.method == "answerCallbackQuery" and body(ans) == {
        "callback_query_id": "q9", "text": "done"}


def test_a_file_sent_to_the_bot_is_downloaded(poster: Poster, tg: FakeTelegram):
    file_id = tg.send_file("f1", "w.yaml", b"name: x\n")
    assert poster.download_file(file_id) == b"name: x\n"


def test_a_file_over_the_limit_is_refused_before_it_is_fetched(poster: Poster, tg: FakeTelegram):
    file_id = tg.send_file("f2", "big.yaml", b"x" * 100)
    with pytest.raises(TelegramError, match="too large"):
        poster.download_file(file_id, max_bytes=10)


def test_a_file_telegram_does_not_know_is_a_telegram_error(poster: Poster, tg: FakeTelegram):
    with pytest.raises(TelegramError):
        poster.download_file("nope")


def test_unpaced_messages_edits_and_documents_neither_wait_nor_delay_posts(
    poster: Poster, tg: FakeTelegram, clock: FakeClock
):
    poster.send_message(CHAT, "paced")  # starts the gap
    poster.send_message(CHAT, "menu", paced=False)
    poster.edit_message_text(CHAT, 1, "menu", paced=False)
    poster.send_document(CHAT, "e.yaml", b"a: 1\n", paced=False)
    assert clock.sleeps == []  # no send waited behind the paced one
    poster.send_message(CHAT, "paced again")
    assert clock.sleeps == [pytest.approx(2.0)]  # the unpaced ones did not move the gap


def test_hearted_belongs_to_the_item_not_the_post(poster: Poster, tg: FakeTelegram, store: PostStore, hearted_log: list):
    other = PostKey(SOURCE, "v", "1")  # the same item, posted by a second Watch
    poster.send_post(CHAT, KEY, post(1, text=""))
    poster.send_post(CHAT, other, post(1, text=""))
    first, second = store.messages(KEY)[0], store.messages(other)[0]
    assert store.posts_of_item(SOURCE, "1") == [other, KEY]  # by Watch name
    assert store.posts_of_item(SOURCE, "2") == [] and not store.is_item_hearted(SOURCE, "1")
    tg.heart(first.chat_id, first.message_id)
    tg.heart(second.chat_id, second.message_id)
    poster.poll_reactions()
    assert store.is_item_hearted(SOURCE, "1")
    tg.heart(first.chat_id, first.message_id, on=False)
    poster.poll_reactions()
    assert store.is_item_hearted(SOURCE, "1") and hearted_log[-1][1] is True  # one ❤ is left
    assert not store.is_hearted(KEY) and store.is_hearted(other)
    tg.heart(second.chat_id, second.message_id, on=False)
    poster.poll_reactions()
    assert not store.is_item_hearted(SOURCE, "1") and hearted_log[-1][1] is False


def test_an_item_stays_hearted_while_any_user_hearts_any_post_of_it(store: PostStore):
    from tgpost import SentMessage

    other = PostKey(SOURCE, "v", "1")
    store.save_progress(KEY, SendProgress(True, 1, (), (SentMessage(1, 10, "header", 0),)))
    store.save_progress(other, SendProgress(True, 1, (), (SentMessage(1, 20, "header", 0),)))
    assert store.set_user_heart(1, 10, 7, True) == (KEY, True)
    assert store.set_user_heart(1, 20, 8, True) == (other, True)
    assert store.set_user_heart(1, 10, 7, False) == (KEY, True)  # the other Post is still hearted
    assert store.set_user_heart(1, 20, 8, False) == (other, False)
    assert store.set_hearted(1, 99, True) is None


def test_forgetting_a_watch_keeping_hearted_items_keeps_their_posts_and_hearts(store: PostStore):
    from tgpost import SentMessage, forget_watch, removed_watch

    hearted, plain = PostKey(SOURCE, "v", "1"), PostKey(SOURCE, "v", "2")
    kept = PostKey(SOURCE, removed_watch("v"), "1")
    for key, message_id in ((hearted, 10), (plain, 20)):
        store.save_progress(key, SendProgress(True, 1, (), (SentMessage(1, message_id, "header", 0),)))
    store.set_user_heart(1, 10, 7, True)
    forget_watch(store._db, SOURCE, "v", keep_hearted=True)  # noqa: SLF001
    assert store.posts_of_item(SOURCE, "1") == [kept] and store.is_item_hearted(SOURCE, "1")
    assert store.messages(kept) != [] and store.messages(hearted) == [] and store.messages(plain) == []
    assert store.chat_of(kept) == 1 and store.chat_of(plain) is None
    assert store.progress(kept).chunks_sent == 1 and store.progress(hearted).chunks_sent == 0
    forget_watch(store._db, SOURCE, removed_watch("v"))  # noqa: SLF001
    assert store.posts_of_item(SOURCE, "1") == [] and not store.is_item_hearted(SOURCE, "1")
