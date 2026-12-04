"""Album merge of late photos, and comments mode edits and resumes, at the Post level."""

from __future__ import annotations

import json

import httpx
import pytest

from tgpost import Post, PostKey, Poster, PostStore, TelegramError
from tgpost.testing import FakeTelegram

from .conftest import SOURCE

CHAT = 111
CHANNEL, GROUP = -1001, -1002
KEY = PostKey(SOURCE, "w", "1")


def make(n: int, *, text: str = "body", caption: str = "Title\nDetail") -> Post:
    return Post(tuple(f"https://img.example/p{i}" for i in range(n)), caption, text, "https://x/1")


def methods(reqs: list) -> list[str]:
    return [r.method for r in reqs]


def extras(store: PostStore) -> list:
    return [m for m in store.messages(KEY) if m.role == "extra"]


def comments(poster: Poster, tg: FakeTelegram) -> None:
    tg.add_channel(CHANNEL, GROUP)
    poster.discover([CHANNEL])


def test_late_photos_are_merged_into_one_album_over_several_updates(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    poster.send_post(CHAT, KEY, make(3))
    poster.update_post(KEY, CHAT, make(4), "-")
    first = extras(store)
    n = len(tg.sent)
    poster.update_post(KEY, CHAT, make(5), "-")
    sent = tg.sent[n:]
    assert methods(sent) == ["deleteMessage", "sendMediaGroup"]
    assert sent[0].json["message_id"] == first[0].message_id  # type: ignore[index]
    assert len(sent[1].media) == 2
    album0 = [m for m in store.messages(KEY) if m.role == "album"][0]
    assert json.loads(sent[1].fields["reply_parameters"]) == {"message_id": album0.message_id}
    n = len(tg.sent)
    poster.update_post(KEY, CHAT, make(6), "-")
    sent = tg.sent[n:]
    assert methods(sent) == ["deleteMessage"] * 2 + ["sendMediaGroup"] and len(sent[-1].media) == 3
    assert [m.pos for m in extras(store)] == [0, 1, 2]
    assert [m.photo_url for m in extras(store)] == [f"https://img.example/p{i}" for i in (3, 4, 5)]
    n = len(tg.sent)
    poster.update_post(KEY, CHAT, make(6), "-")  # idle
    assert tg.sent[n:] == []


def test_late_photos_merge_in_comments_mode_in_the_thread(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    comments(poster, tg)
    poster.send_post(CHANNEL, KEY, make(3))
    poster.update_post(KEY, CHANNEL, make(4), "-")
    n = len(tg.sent)
    poster.update_post(KEY, CHANNEL, make(5), "-")
    sent = tg.sent[n:]
    album0 = [m for m in store.messages(KEY) if m.role == "album"][0]
    forward = tg.forwards[(CHANNEL, album0.message_id)]
    assert methods(sent) == ["deleteMessage", "sendMediaGroup"]
    assert sent[0].json["chat_id"] == GROUP and sent[1].chat_id == str(GROUP)  # type: ignore[index]
    assert json.loads(sent[1].fields["reply_parameters"]) == {"message_id": forward}
    assert {m.chat_id for m in extras(store)} == {GROUP} and len(extras(store)) == 2


def test_text_only_post_merges_late_photos(poster: Poster, tg: FakeTelegram, store: PostStore):
    comments(poster, tg)
    poster.send_post(CHANNEL, KEY, make(0))
    poster.update_post(KEY, CHANNEL, make(1), "-")
    n = len(tg.sent)
    poster.update_post(KEY, CHANNEL, make(2), "-")
    assert methods(tg.sent[n:]) == ["deleteMessage", "sendMediaGroup"]
    assert len(extras(store)) == 2


def test_old_separate_extras_are_not_merged_without_new_photos(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    poster.send_post(CHAT, KEY, make(3))
    poster.update_post(KEY, CHAT, make(4), "-")
    poster.update_post(KEY, CHAT, make(5), "-")
    n = len(tg.sent)
    poster.update_post(KEY, CHAT, make(5), "-")
    assert tg.sent[n:] == []


def test_comments_mode_edits_stay_in_the_channel_and_the_thread(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    comments(poster, tg)
    poster.send_post(CHANNEL, KEY, make(3))
    n = len(tg.sent)
    poster.update_post(KEY, CHANNEL, make(3, caption="New\nDetail", text="new body"), "-")
    edits = tg.sent[n:]
    assert sorted(methods(edits)) == ["editMessageCaption", "editMessageText"]
    by = {r.method: r.json for r in edits}
    assert by["editMessageCaption"]["chat_id"] == CHANNEL  # type: ignore[index]
    assert by["editMessageText"]["chat_id"] == GROUP  # type: ignore[index]


def test_a_comments_mode_send_resumes_after_a_failure(
    poster: Poster, tg: FakeTelegram, store: PostStore
):
    comments(poster, tg)
    tg.tg_script = lambda r, n: (
        httpx.Response(400, json={"ok": False, "description": "boom"})
        if r.method == "sendMessage" else None
    )
    with pytest.raises(TelegramError):
        poster.send_post(CHANNEL, KEY, make(3))
    progress = store.progress(KEY)
    assert progress.album_sent and progress.post_ids
    tg.tg_script = lambda r, n: None
    n = len(tg.sent)
    poster.send_post(CHANNEL, KEY, make(3))
    assert methods(tg.sent[n:]) == ["sendMessage"]  # no second album
    assert str(tg.sent[-1].chat_id) == str(GROUP)
    assert [m.role for m in store.messages(KEY)].count("album") == 3
