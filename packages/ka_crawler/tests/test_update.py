"""Ticket 09: message map, heart reactions, rechecks, edits, gone and no-longer-matching."""

from __future__ import annotations

import json
import random
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest

from ka_crawler.client import Blocked, KaClient, ListingGone
from ka_crawler.cycle import RuntimeState
from ka_crawler.posting import GONE_PREFIX, RESERVED_PREFIX, make_poster, post_key
from tgpost import ALLOWED_UPDATES, CAPTION_LIMIT, Poster
from ka_crawler.store import Store
from tgpost import SentMessage
from tgpost.testing import deleted_messages

from .conftest import (
    fixture_text, CHAT, TOKEN, FakeClock, World, item, listing_html, listing_id, make_config, make_search,
    photo_url, with_description, with_photos, with_price, with_reserved, with_title,
)
from .test_cycle import CHANNEL, GROUP, Comments, cycle, json_of

NAME = "private_vb"
AD = listing_id(NAME)
NOT_MODIFIED = httpx.Response(
    400, json={"ok": False, "description": "Bad Request: message is not modified"}
)


class Scene:
    """One listing, posted by a first cycle; `set` changes it on the fake site."""

    def __init__(
        self, store: Store, clock: FakeClock, *, photos: list[int] | None = None,
        desc: str = "Erste Beschreibung", title: str | None = None, price: str | None = None,
        comments: bool = False, reserved: bool = False, name: str = NAME, **search_kw: Any,
    ) -> None:
        self.store, self.clock, self.name, self.ad = store, clock, name, listing_id(name)
        self.photos = [0, 1, 2] if photos is None else photos
        self.desc, self.title, self.price, self.reserved = desc, title, price, reserved
        self.w = World()
        self.w.set_search(item(name))
        if comments:
            self.w.add_channel(CHANNEL, GROUP)
        self.cfg = make_config(make_search(chat_id=CHANNEL if comments else CHAT, **search_kw))
        self.runner = Comments(self.w, clock, store, self.cfg) if comments else None
        store.mark_seeded("rad")
        self.set()

    def page(self) -> str:
        p = with_description(
            with_photos(listing_html(self.name), [photo_url(i) for i in self.photos]), self.desc
        )
        if self.title is not None:
            p = with_title(p, self.title)
        if self.price is not None:
            p = with_price(p, self.price)
        return with_reserved(p, self.reserved)

    def set(self, **changes: Any) -> None:
        for key, value in changes.items():
            setattr(self, key, value)
        self.w.add_listing(self.name, self.page())

    def cycle(self) -> None:
        if self.runner is not None:
            self.runner.cycle()
        else:
            cycle(self.w, self.clock, self.store, self.cfg, state=RuntimeState())

    def rows(self, role: str | None = None) -> list[SentMessage]:
        return [m for m in self.store.posts.messages(post_key("rad", self.ad)) if role in (None, m.role)]

    def first(self) -> SentMessage:
        return self.rows("album")[0] if self.rows("album") else self.rows("header")[0]

    def heart(self, row: SentMessage | None = None, **kw: Any) -> None:
        row = row or self.first()
        self.w.heart(row.chat_id, row.message_id, **kw)

    def watch(self) -> None:
        """Heart the post and let a cycle pick the heart up."""
        self.heart()
        self.cycle()
        assert self.rec().watched

    def rec(self):  # noqa: ANN201
        rec = self.store.get("rad", self.ad)
        assert rec is not None
        return rec

    def since(self, n: int) -> list:
        return self.w.sent[n:]

    def fetches(self) -> int:
        return sum(1 for r in self.w.ka_requests if r.url.path.startswith("/s-anzeige/"))


@pytest.fixture
def scene(store: Store, clock: FakeClock) -> Scene:
    s = Scene(store, clock)
    s.cycle()
    return s


def methods(reqs: list) -> list[str]:
    return [r.method for r in reqs]


# ---- message map ------------------------------------------------------------------------
def test_plain_chat_post_is_mapped_message_by_message(scene: Scene):
    album, desc = scene.rows("album"), scene.rows("desc")
    assert [(m.chat_id, m.pos, m.photo_url) for m in album] == [
        (CHAT, i, photo_url(i)) for i in range(3)
    ]
    assert "Triban" in (album[0].text or "") and album[1].text is None
    assert [(m.chat_id, m.pos, m.text) for m in desc] == [(CHAT, 0, "Erste Beschreibung")]
    assert len({m.message_id for m in scene.rows()}) == 4
    assert scene.rec().url is not None and scene.rec().url.startswith("https://www.kleinanzeigen.de")


def test_text_only_post_is_mapped_as_header(store: Store, clock: FakeClock):
    s = Scene(store, clock, photos=[], desc="Kurz")
    s.cycle()
    rows = s.rows()
    assert [(m.role, m.pos) for m in rows] == [("header", 0)]
    assert "Kurz" in (rows[0].text or "")


def test_long_text_only_post_maps_every_chunk(store: Store, clock: FakeClock):
    s = Scene(store, clock, photos=[], desc="\n".join(f"Zeile {i:04d} " + "x" * 80 for i in range(120)))
    s.cycle()
    assert [(m.role, m.pos) for m in s.rows()] == [("header", 0), ("desc", 0), ("desc", 1)]


def test_comments_mode_maps_album_in_channel_and_description_in_discussion_group(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, comments=True)
    s.cycle()
    assert {m.chat_id for m in s.rows("album")} == {CHANNEL}
    assert [(m.chat_id, m.text) for m in s.rows("desc")] == [(GROUP, "Erste Beschreibung")]


def test_comments_mode_text_only_maps_header_in_channel(store: Store, clock: FakeClock):
    s = Scene(store, clock, comments=True, photos=[])
    s.cycle()
    assert [(m.role, m.chat_id) for m in s.rows()] == [("header", CHANNEL), ("desc", GROUP)]


def test_partial_send_keeps_ids_of_confirmed_messages_and_resume_adds_the_rest(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock)
    s.w.tg_script = lambda r, n: httpx.Response(400) if r.method == "sendMessage" else None
    s.cycle()
    assert [m.role for m in s.rows()] == ["album"] * 3  # the album survived the failure
    assert not s.rec().notified
    s.w.tg_script = lambda r, n: None
    s.cycle()
    assert [m.role for m in s.rows()] == ["album"] * 3 + ["desc"]
    assert methods(s.w.sent).count("sendMediaGroup") == 1


# ---- reactions --------------------------------------------------------------------------
@pytest.mark.parametrize("emoji", ["❤", "❤️"])
def test_heart_in_a_chat_starts_watching_and_removing_it_stops(scene: Scene, emoji: str):
    scene.heart(emoji=emoji)
    scene.cycle()
    assert scene.rec().watched
    scene.heart(on=False, emoji=emoji)
    scene.cycle()
    assert not scene.rec().watched


def test_other_reactions_do_not_watch(scene: Scene):
    row = scene.first()
    scene.w.queue_update({"message_reaction": {
        "chat": {"id": row.chat_id}, "message_id": row.message_id, "old_reaction": [],
        "new_reaction": [{"type": "emoji", "emoji": "👍"}, {"type": "custom_emoji", "custom_emoji_id": "1"}],
    }})
    scene.cycle()
    assert not scene.rec().watched


def test_watched_until_no_message_of_the_listing_is_hearted(scene: Scene):
    a, b = scene.rows("album")[0], scene.rows("desc")[0]
    scene.heart(a)
    scene.heart(b)
    scene.cycle()
    scene.heart(a, on=False)
    scene.cycle()
    assert scene.rec().watched  # the description is still hearted
    scene.heart(b, on=False)
    scene.cycle()
    assert not scene.rec().watched


def test_channel_reaction_counts_set_and_clear_watching(store: Store, clock: FakeClock):
    s = Scene(store, clock, comments=True)
    s.cycle()
    post = s.first()
    s.w.heart_count(post.chat_id, post.message_id, 2)
    s.cycle()
    assert s.rec().watched
    s.w.heart_count(post.chat_id, post.message_id, 0)
    s.cycle()
    assert not s.rec().watched


def test_reaction_on_unmapped_message_is_ignored(scene: Scene):
    scene.w.heart(CHAT, 999999)
    scene.cycle()
    assert not scene.rec().watched


def test_listing_posted_without_a_map_is_not_tracked(store: Store, clock: FakeClock):
    s = Scene(store, clock)
    store.save("rad", s.ad, teaser_hash="x", desc_hash="y", matched=True, notified=True)
    s.w.heart(CHAT, 501)
    s.cycle()
    assert not s.rec().watched and s.w.sent == []


def test_every_getupdates_call_sends_the_full_allowed_updates_list(scene: Scene):
    scene.cycle()
    polls = [q for q in scene.w.queries if q.method == "getUpdates"]
    assert polls and all(json_of(q)["allowed_updates"] == ALLOWED_UPDATES for q in polls)
    assert ALLOWED_UPDATES == [
        "message", "message_reaction", "message_reaction_count", "callback_query",
        "my_chat_member"]
    assert all(json_of(q)["timeout"] == 0 for q in polls)


def test_cycle_start_drain_records_forwards(store: Store, clock: FakeClock):
    s = Scene(store, clock, comments=True)
    foreign = s.w._posted(CHANNEL, 1)[0]["message_id"]
    s.cycle()
    assert store.posts.get_forward(CHANNEL, foreign) is not None


def test_reactions_seen_while_waiting_for_a_forward_are_recorded(store: Store, clock: FakeClock):
    s = Scene(store, clock, comments=True)
    s.cycle()
    post = s.first()
    other = Scene(store, clock, comments=True, name="top", photos=[0])  # a second listing
    s.w.listings.update(other.w.listings)
    s.w.set_search(item(NAME), item("top"))
    s.w.forward_delay_polls = 1  # the forward of the new post comes with the second poll
    s.w._updates.append((s.w._polls + 3, {"update_id": 900, "message_reaction": {
        "chat": {"id": post.chat_id}, "message_id": post.message_id,
        "old_reaction": [], "new_reaction": [{"type": "emoji", "emoji": "❤"}],
    }}))
    s.cycle()
    assert s.w.waits()
    assert s.rec().watched


def test_dry_run_polls_no_reactions(clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos")
    cycle(w, clock, Store(":memory:"), make_config(make_search()), dry_run=True)
    assert w.tg_calls == 0


# ---- which listings are rechecked -------------------------------------------------------
def test_only_watched_listings_are_refetched(scene: Scene):
    scene.cycle()
    before = scene.fetches()
    scene.cycle()
    assert scene.fetches() == before  # posted, not hearted: never fetched again
    scene.watch()
    before = scene.fetches()
    scene.cycle()
    assert scene.fetches() == before + 1  # hearted: fetched once per cycle (results page + recheck)


def test_watched_listing_missing_from_results_is_fetched_from_its_stored_url(scene: Scene):
    scene.watch()
    scene.w.search_pages[1] = fixture_text("search_empty.html")  # it dropped off the results
    before = scene.fetches()
    scene.cycle()
    assert scene.fetches() == before + 1
    last = [r for r in scene.w.ka_requests if r.url.path.startswith("/s-anzeige/")][-1]
    assert last.url.path.endswith(scene.ad + "-217-4260") or scene.ad in last.url.path


def test_unhearted_listing_changes_are_ignored(scene: Scene):
    n = len(scene.w.sent)
    scene.set(title="Anderer Titel", desc="Ganz neu")
    scene.cycle()
    assert scene.since(n) == []


# ---- edits ------------------------------------------------------------------------------
def test_nothing_changed_means_no_telegram_call(scene: Scene):
    scene.watch()
    n = len(scene.w.sent)
    scene.cycle()
    assert scene.since(n) == []


def test_title_and_price_change_edits_the_caption_of_slot_zero(scene: Scene):
    scene.watch()
    slot0 = scene.rows("album")[0]
    n = len(scene.w.sent)
    scene.set(title="Neuer Titel", price="99 €")
    scene.cycle()
    edit, _notice = scene.since(n)  # the price change is told in a Change notice
    assert edit.method == "editMessageCaption"
    payload = json_of(edit)
    assert (payload["chat_id"], payload["message_id"]) == (CHAT, slot0.message_id)
    assert payload["caption"].startswith("Neuer Titel\n99 €\n")
    assert scene.rows("album")[0].text == payload["caption"]
    scene.cycle()
    assert len(scene.w.sent) == n + 2  # confirmed: not edited, not told again


def test_reserved_listing_gets_the_prefix_and_loses_it_again(scene: Scene):
    scene.watch()
    original = scene.rows("album")[0].text
    n = len(scene.w.sent)
    scene.set(reserved=True)
    scene.cycle()
    edit, _notice = scene.since(n)
    assert edit.method == "editMessageCaption"
    assert json_of(edit)["caption"] == RESERVED_PREFIX + original
    scene.cycle()
    assert len(scene.w.sent) == n + 2
    scene.set(reserved=False)
    scene.cycle()
    (_, _, back, _) = scene.since(n)
    assert json_of(back)["caption"] == original


def test_unhearted_listing_becoming_reserved_is_ignored(scene: Scene):
    n = len(scene.w.sent)
    scene.set(reserved=True)
    scene.cycle()
    assert scene.since(n) == []


def test_text_header_is_edited_with_edit_message_text(store: Store, clock: FakeClock):
    s = Scene(store, clock, photos=[], desc="Kurz")
    s.cycle()
    s.watch()
    n = len(s.w.sent)
    s.set(title="Neuer Titel")
    s.cycle()
    (edit,) = s.since(n)
    assert edit.method == "editMessageText"
    assert json_of(edit)["message_id"] == s.rows("header")[0].message_id
    assert json_of(edit)["text"].startswith("Neuer Titel\n")
    assert json_of(edit)["text"].endswith("Kurz")
    assert json_of(edit)["link_preview_options"] == {"is_disabled": True}


def test_description_chunk_is_edited(scene: Scene):
    scene.watch()
    chunk = scene.rows("desc")[0]
    n = len(scene.w.sent)
    scene.set(desc="Zweite Beschreibung")
    scene.cycle()
    (edit,) = scene.since(n)
    assert edit.method == "editMessageText"
    assert (json_of(edit)["message_id"], json_of(edit)["text"]) == (
        chunk.message_id, "Zweite Beschreibung")


LONG = "\n".join(f"Zeile {i:04d} " + "x" * 80 for i in range(120))  # three chunks


def test_growing_description_sends_new_chunks_and_shrinking_deletes_them(store: Store, clock: FakeClock):
    s = Scene(store, clock)
    s.cycle()
    s.watch()
    n = len(s.w.sent)
    s.set(desc=LONG)
    s.cycle()
    sent = s.since(n)
    assert methods(sent)[0] == "editMessageText" and methods(sent)[1:] == ["sendMessage"] * 2
    assert all(json_of(r)["chat_id"] == CHAT for r in sent)
    assert [m.pos for m in s.rows("desc")] == [0, 1, 2]
    joined = "".join(m.text or "" for m in s.rows("desc"))
    assert joined == LONG
    dropped = s.rows("desc")[1:]
    n = len(s.w.sent)
    s.set(desc="Kurz")
    s.cycle()
    sent = s.since(n)
    assert methods(sent) == ["editMessageText", "deleteMessage", "deleteMessage"]
    assert {json_of(r)["message_id"] for r in sent[1:]} == {m.message_id for m in dropped}
    assert [m.pos for m in s.rows("desc")] == [0]


def test_comments_mode_description_edits_and_new_chunks_stay_in_the_thread(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, comments=True)
    s.cycle()
    s.watch()
    n = len(s.w.sent)
    s.set(desc=LONG)
    s.cycle()
    sent = s.since(n)
    assert methods(sent) == ["editMessageText", "sendMessage", "sendMessage"]
    assert all(json_of(r)["chat_id"] == GROUP for r in sent)
    forward = s.w.forwards[(CHANNEL, s.rows("album")[0].message_id)]
    assert all(json_of(r)["reply_parameters"] == {"message_id": forward} for r in sent[1:])
    assert {m.chat_id for m in s.rows("desc")} == {GROUP}


def test_comments_mode_title_change_edits_the_channel_post(store: Store, clock: FakeClock):
    s = Scene(store, clock, comments=True)
    s.cycle()
    s.watch()
    n = len(s.w.sent)
    s.set(title="Neu")
    s.cycle()
    (edit,) = s.since(n)
    assert edit.method == "editMessageCaption" and json_of(edit)["chat_id"] == CHANNEL


# ---- photos -----------------------------------------------------------------------------
def test_changed_photo_in_a_slot_is_replaced_with_edit_message_media(scene: Scene):
    scene.watch()
    slot1 = scene.rows("album")[1]
    n, images = len(scene.w.sent), len(scene.w.image_requests)
    scene.set(photos=[0, 7, 2])
    scene.cycle()
    (edit,) = scene.since(n)
    assert edit.method == "editMessageMedia"
    assert edit.fields["chat_id"] == str(CHAT) and edit.fields["message_id"] == str(slot1.message_id)
    media = json.loads(edit.fields["media"])
    assert media["type"] == "photo" and "caption" not in media
    assert media["media"] == "attach://photo.jpg"
    assert edit.files["photo.jpg"].startswith(b"\xff\xd8JPEG") and b"photo7" in edit.files["photo.jpg"]
    assert len(scene.w.image_requests) == images + 1
    assert scene.rows("album")[1].photo_url == photo_url(7)


def test_replacing_the_first_photo_keeps_the_caption(scene: Scene):
    scene.watch()
    n = len(scene.w.sent)
    scene.set(photos=[9, 1, 2], title="Neuer Titel")
    scene.cycle()
    (edit,) = scene.since(n)  # one request does both
    assert edit.method == "editMessageMedia"
    assert json.loads(edit.fields["media"])["caption"].startswith("Neuer Titel\n")
    assert scene.rows("album")[0].text.startswith("Neuer Titel")  # type: ignore[union-attr]


def test_extra_photos_follow_the_description_as_replies_in_the_chat(scene: Scene):
    scene.watch()
    slot0 = scene.rows("album")[0]
    n = len(scene.w.sent)
    scene.set(photos=[0, 1, 2, 3, 4])
    scene.cycle()
    (extra,) = scene.since(n)
    assert extra.method == "sendMediaGroup" and extra.chat_id == str(CHAT)
    assert len(extra.media) == 2 and all(k.startswith("photo") for k in extra.files)
    assert json.loads(extra.fields["reply_parameters"]) == {"message_id": slot0.message_id}
    assert [(m.pos, m.photo_url) for m in scene.rows("extra")] == [
        (0, photo_url(3)), (1, photo_url(4))]
    assert scene.rows("extra")[0].chat_id == CHAT


def test_a_single_extra_photo_is_sent_with_send_photo(scene: Scene):
    scene.watch()
    n = len(scene.w.sent)
    scene.set(photos=[0, 1, 2, 3])
    scene.cycle()
    (extra,) = scene.since(n)
    assert extra.method == "sendPhoto" and "photo" in extra.files
    assert [m.photo_url for m in scene.rows("extra")] == [photo_url(3)]


def test_extra_photos_in_comments_mode_go_to_the_thread(store: Store, clock: FakeClock):
    s = Scene(store, clock, comments=True)
    s.cycle()
    s.watch()
    n = len(s.w.sent)
    s.set(photos=[0, 1, 2, 3, 4])
    s.cycle()
    (extra,) = s.since(n)
    forward = s.w.forwards[(CHANNEL, s.rows("album")[0].message_id)]
    assert extra.method == "sendMediaGroup" and extra.chat_id == str(GROUP)
    assert json.loads(extra.fields["reply_parameters"]) == {"message_id": forward}
    assert {m.chat_id for m in s.rows("extra")} == {GROUP}


def test_photos_beyond_a_full_album_become_extras(store: Store, clock: FakeClock):
    s = Scene(store, clock, photos=list(range(10)))
    s.cycle()
    assert len(s.rows("album")) == 10
    s.watch()
    n = len(s.w.sent)
    s.set(photos=list(range(12)))
    s.cycle()
    (extra,) = s.since(n)
    assert extra.method == "sendMediaGroup" and len(extra.media) == 2


def test_extra_photos_are_chunked_into_groups_of_ten(store: Store, clock: FakeClock):
    s = Scene(store, clock, photos=[])
    s.cycle()
    s.watch()
    n = len(s.w.sent)
    s.set(photos=list(range(25)))
    s.cycle()
    sent = s.since(n)
    assert [(r.method, len(r.media) if r.method == "sendMediaGroup" else 1) for r in sent] == [
        ("sendMediaGroup", 10), ("sendMediaGroup", 10), ("sendMediaGroup", 5)]
    assert [m.pos for m in s.rows("extra")] == list(range(25))


def test_text_only_post_that_gets_photos_sends_them_as_extras(store: Store, clock: FakeClock):
    s = Scene(store, clock, photos=[])
    s.cycle()
    s.watch()
    header = s.rows("header")[0]
    n = len(s.w.sent)
    s.set(photos=[0, 1])
    s.cycle()
    (extra,) = s.since(n)
    assert extra.method == "sendMediaGroup"
    assert json.loads(extra.fields["reply_parameters"]) == {"message_id": header.message_id}
    assert s.rows("album") == []


def test_extra_photos_are_edited_and_removed_on_later_changes(scene: Scene):
    scene.watch()
    scene.set(photos=[0, 1, 2, 3, 4])
    scene.cycle()
    extras = scene.rows("extra")
    n = len(scene.w.sent)
    scene.set(photos=[0, 1, 2, 3, 8, 5])  # slot 5 replaced, one more added: one album again
    scene.cycle()
    sent = scene.since(n)
    assert methods(sent) == ["deleteMessage", "deleteMessage", "sendMediaGroup"]
    assert {json_of(r)["message_id"] for r in sent[:2]} == {m.message_id for m in extras}
    assert [(m.pos, m.photo_url) for m in scene.rows("extra")] == [
        (0, photo_url(3)), (1, photo_url(8)), (2, photo_url(5))]
    n = len(scene.w.sent)
    scene.set(photos=[0, 1, 2])
    scene.cycle()
    sent = scene.since(n)
    assert methods(sent) == ["deleteMessage"] * 3
    assert scene.rows("extra") == []


def test_fewer_photos_delete_surplus_slots_but_never_slot_zero(scene: Scene):
    scene.watch()
    slots = scene.rows("album")
    n = len(scene.w.sent)
    scene.set(photos=[0])
    scene.cycle()
    sent = scene.since(n)
    assert methods(sent) == ["deleteMessage"] * 2
    assert {json_of(r)["message_id"] for r in sent} == {slots[1].message_id, slots[2].message_id}
    n = len(scene.w.sent)
    scene.set(photos=[], title="Neu")
    scene.cycle()
    (edit,) = scene.since(n)  # no photos left: slot 0 keeps its photo, only the caption changes
    assert edit.method == "editMessageCaption"
    assert [m.photo_url for m in scene.rows("album")] == [photo_url(0)]


def test_failed_photo_download_is_retried_next_cycle(scene: Scene):
    scene.watch()
    scene.set(photos=[0, 7, 2])
    orig = scene.w._handle
    scene.w.client = httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(500) if r.url.host == "img.kleinanzeigen.de" else orig(r)
        ), follow_redirects=True,
    )
    n = len(scene.w.sent)
    scene.cycle()
    assert scene.since(n) == [] and scene.rows("album")[1].photo_url == photo_url(1)
    scene.w.client = httpx.Client(transport=httpx.MockTransport(orig), follow_redirects=True)
    scene.cycle()
    assert methods(scene.since(n)) == ["editMessageMedia"]


# ---- failures ---------------------------------------------------------------------------
def test_message_is_not_modified_counts_as_success(scene: Scene):
    scene.watch()
    scene.set(title="Neu")
    scene.w.tg_script = lambda r, n: NOT_MODIFIED if r.method == "editMessageCaption" else None
    scene.cycle()
    assert scene.rows("album")[0].text.startswith("Neu\n")  # type: ignore[union-attr]
    count = len(scene.w.sent)
    scene.cycle()
    assert len(scene.w.sent) == count  # not retried


def test_failed_edit_leaves_state_untouched_and_is_retried_next_cycle(scene: Scene):
    scene.watch()
    old = scene.rows("album")[0].text
    scene.set(title="Neu")
    scene.w.tg_script = lambda r, n: httpx.Response(400) if r.method == "editMessageCaption" else None
    scene.cycle()
    assert scene.rows("album")[0].text == old
    scene.w.tg_script = lambda r, n: None
    scene.cycle()
    assert scene.rows("album")[0].text.startswith("Neu\n")  # type: ignore[union-attr]


def test_a_message_the_user_deleted_is_dropped_from_the_map(scene: Scene):
    scene.watch()
    gone = scene.rows("desc")[0]
    scene.set(desc="Andere")
    scene.w.tg_script = lambda r, n: httpx.Response(
        400, json={"ok": False, "description": "Bad Request: message to edit not found"}
    ) if r.method == "editMessageText" else None
    scene.cycle()
    assert gone.message_id not in {m.message_id for m in scene.rows()}


# ---- gone -------------------------------------------------------------------------------
@pytest.mark.parametrize("how", ["redirect", 404, 410])
def test_gone_listing_gets_its_caption_marked_and_tracking_stops(scene: Scene, how: object):
    scene.watch()
    slot0 = scene.rows("album")[0]
    caption = slot0.text
    n = len(scene.w.sent)
    if how == "redirect":
        scene.w.listing_redirect.add(scene.ad)
    else:
        scene.w.listing_status[scene.ad] = int(how)  # type: ignore[call-overload]
    scene.cycle()
    _notice, edit = scene.since(n)  # the Change notice replies to the Post, which is then marked
    assert edit.method == "editMessageCaption"
    assert json_of(edit)["message_id"] == slot0.message_id
    assert json_of(edit)["caption"] == GONE_PREFIX + (caption or "")
    assert scene.rec().watched is False and scene.rows() == []
    count, fetched = len(scene.w.sent), scene.fetches()
    scene.cycle()
    assert len(scene.w.sent) == count
    assert scene.fetches() == fetched  # no longer tracked: not fetched again


def test_gone_listing_is_found_even_when_it_left_the_results_page(scene: Scene):
    scene.watch()
    scene.w.search_pages[1] = fixture_text("search_empty.html")
    scene.w.listing_redirect.add(scene.ad)
    n = len(scene.w.sent)
    scene.cycle()
    assert methods(scene.since(n)) == ["sendMessage", "editMessageCaption"]


def test_gone_caption_is_trimmed_to_the_limit_keeping_the_link(store: Store, clock: FakeClock):
    s = Scene(store, clock, title="Rennrad " * 200)
    s.cycle()
    s.watch()
    assert len(s.rows("album")[0].text or "") <= CAPTION_LIMIT
    s.w.listing_redirect.add(s.ad)
    n = len(s.w.sent)
    s.cycle()
    caption = json_of(s.since(n)[1])["caption"]
    assert caption.startswith(GONE_PREFIX) and len(caption) <= CAPTION_LIMIT
    assert caption.endswith(s.rec().url or "x")


def test_gone_text_only_post_marks_the_header(store: Store, clock: FakeClock):
    s = Scene(store, clock, photos=[])
    s.cycle()
    s.watch()
    s.w.listing_status[s.ad] = 404
    n = len(s.w.sent)
    s.cycle()
    _notice, edit = s.since(n)
    assert edit.method == "editMessageText" and json_of(edit)["text"].startswith(GONE_PREFIX)


def test_gone_marking_that_fails_is_retried(scene: Scene):
    scene.watch()
    scene.w.listing_redirect.add(scene.ad)
    scene.w.tg_script = lambda r, n: httpx.Response(500) if r.method == "editMessageCaption" else None
    scene.clock.sleep = lambda s: None  # type: ignore[method-assign]
    scene.cycle()
    assert scene.rec().watched and scene.rows()
    scene.w.tg_script = lambda r, n: None
    scene.cycle()
    assert not scene.rec().watched and scene.rows() == []


def test_redirect_that_is_not_followed_and_404_are_recognised_by_the_client():
    def handler(req: httpx.Request) -> httpx.Response:
        if "gone" in req.url.path:
            return httpx.Response(301, headers={"location": "/s-fahrraeder/sachsen/c217l3799"})
        if "moved" in req.url.path:
            return httpx.Response(301, headers={"location": "/s-anzeige/neu/1-2-3"})
        return httpx.Response(500)

    ka = KaClient(httpx.Client(transport=httpx.MockTransport(handler)), lambda s: None, random.Random(1))
    with pytest.raises(ListingGone):
        ka.get_listing_page("https://www.kleinanzeigen.de/s-anzeige/gone/1-2-3")
    with pytest.raises(Exception) as err:
        ka.get_listing_page("https://www.kleinanzeigen.de/s-anzeige/moved/1-2-3")
    assert not isinstance(err.value, ListingGone)  # a slug change is not a deletion
    with pytest.raises(Exception) as err:
        ka.get_listing_page("https://www.kleinanzeigen.de/s-anzeige/x/1-2-3")
    assert not isinstance(err.value, ListingGone)  # a 500 is a failure, not a deletion


# ---- no longer matching -----------------------------------------------------------------
def test_listing_that_stops_matching_has_every_message_deleted_but_stays_watched(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, match={"none": ["defekt"]})
    s.cycle()
    s.set(photos=[0, 1, 2, 3, 4])
    s.watch()
    s.cycle()
    ids = {m.message_id for m in s.rows()}
    assert len(ids) == 3 + 1 + 2
    n = len(s.w.sent)
    s.set(desc="jetzt defekt")
    s.cycle()
    sent = s.since(n)
    assert methods(sent) == ["deleteMessages"]  # one batch: the Post vanishes together
    assert {m for _, m in deleted_messages(sent)} == ids
    rec = s.rec()
    assert rec.watched and not rec.notified and rec.matched is False
    prog = s.store.posts.progress(post_key("rad", s.ad))
    assert s.rows() == [] and prog.album_sent is False and prog.chunks_sent == 0
    count = len(s.w.sent)
    s.cycle()
    assert len(s.w.sent) == count  # still not matching: nothing happens


def test_listing_is_reposted_when_it_matches_again_and_stays_watched(store: Store, clock: FakeClock):
    s = Scene(store, clock, match={"none": ["defekt"]})
    s.cycle()
    s.watch()
    old_ids = {m.message_id for m in s.rows()}
    s.set(desc="defekt")
    s.cycle()
    s.set(desc="Wieder gut")
    n = len(s.w.sent)
    s.cycle()
    assert methods(s.since(n)) == ["sendMediaGroup", "sendMessage"]
    new = s.rows()
    assert len(new) == 4 and not old_ids & {m.message_id for m in new}
    rec = s.rec()
    assert rec.notified and rec.watched
    count = len(s.w.sent)
    s.cycle()
    assert len(s.w.sent) == count
    # the new post's hearts decide from now on: removing one (none is hearted) unwatches
    s.heart(s.first(), on=False)
    s.cycle()
    assert not s.rec().watched


def test_private_only_is_part_of_matching(store: Store, clock: FakeClock):
    s = Scene(store, clock, name="commercial", private_only=True)
    assert not s.w.sent  # a commercial seller never matched in the first place
    s.cycle()
    assert s.w.sent == []


def test_failed_delete_is_retried_and_does_not_forget_the_post(store: Store, clock: FakeClock):
    s = Scene(store, clock, match={"none": ["defekt"]})
    s.cycle()
    s.watch()
    s.set(desc="defekt")
    s.w.tg_script = lambda r, n: (
        httpx.Response(400) if r.method in ("deleteMessage", "deleteMessages") else None)
    s.cycle()
    assert s.rec().notified and len(s.rows()) == 4
    s.w.tg_script = lambda r, n: None
    s.cycle()
    assert not s.rec().notified and s.rows() == []


def heart(store: Store, chat: int, msg: int, user: int, on: bool) -> None:
    """What a Poster does on a heart: record it, tell the listing store."""
    change = store.posts.set_user_heart(chat, msg, user, on)
    if change is not None:
        store.on_hearted(*change)


# ---- migration --------------------------------------------------------------------------
def test_old_database_is_migrated_in_place(tmp_path: Path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE searches (search_name TEXT PRIMARY KEY, seeded_at TEXT NOT NULL);
        CREATE TABLE listings (
            search_name TEXT NOT NULL, ad_id TEXT NOT NULL, teaser_hash TEXT NOT NULL,
            desc_hash TEXT, matched INTEGER, notified INTEGER NOT NULL DEFAULT 0,
            first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, notified_at TEXT,
            album_sent INTEGER NOT NULL DEFAULT 0, chunks_sent INTEGER NOT NULL DEFAULT 0,
            post_ids TEXT, PRIMARY KEY (search_name, ad_id));
        CREATE TABLE forwards (
            channel_id INTEGER NOT NULL, channel_msg_id INTEGER NOT NULL,
            discussion_id INTEGER NOT NULL, discussion_msg_id INTEGER NOT NULL,
            PRIMARY KEY (channel_id, channel_msg_id));
        INSERT INTO searches VALUES ('rad', 'x');
        INSERT INTO listings VALUES ('rad', '42', 'th', 'dh', 1, 1, 'a', 'b', 'c', 1, 2, '5,6');
        INSERT INTO forwards VALUES (1, 2, 3, 4);
        """
    )
    db.commit()
    db.close()
    store = Store(path)
    rec = store.get("rad", "42")
    assert rec is not None and rec.notified and store.posts.progress(post_key("rad", "42")).chunks_sent == 2 and store.posts.progress(post_key("rad", "42")).post_ids == (5, 6)
    assert rec.url is None and rec.watched is False
    assert store.posts.messages(post_key("rad", "42")) == []
    assert store.posts.get_forward(1, 2) == (3, 4) and store.is_seeded("rad")
    store.posts.add_messages(post_key("rad", "42"), [SentMessage(1, 7, "album", 0, "u", "t")])
    heart(store, 1, 7, 100, True)  # table heart_users is created in place
    heart(store, 1, 7, 200, True)
    heart(store, 1, 7, 100, False)
    assert store.watched("rad")[0].ad_id == "42"
    heart(store, 1, 7, 200, False)
    assert store.watched("rad") == []
    heart(store, 1, 7, 100, True)
    store.close()
    again = Store(path)  # opening twice is a no-op
    assert again.posts.messages(post_key("rad", "42"))[0].photo_url == "u"
    again.close()


# ---- follow-up fixes after review -------------------------------------------------------
CANT_DELETE = httpx.Response(
    400, json={"ok": False, "description": "Bad Request: message can't be deleted for everyone"}
)
NOT_FOUND = httpx.Response(
    400, json={"ok": False, "description": "Bad Request: message to delete not found"}
)
STALE = "❌ Passt nicht mehr zum Filter"


def only(method: str, reqs: list) -> list:
    return [r for r in reqs if r.method == method]


# 1. undeletable messages
@pytest.mark.parametrize("edits_fail", [False, True])
def test_undeletable_messages_are_neutralised_and_dropped_when_the_listing_stops_matching(
    store: Store, clock: FakeClock, edits_fail: bool
):
    s = Scene(store, clock, match={"none": ["defekt"]})
    s.cycle()
    s.set(photos=[0, 1, 2, 3, 4])
    s.watch()
    s.cycle()
    ids = {m.message_id for m in s.rows()}
    assert len(ids) == 6
    s.set(desc="jetzt defekt")

    sent: list[Any] = []  # every request, also those the script answered itself

    def script(r: Any, _: int) -> httpx.Response | None:
        sent.append(r)
        if r.method in ("deleteMessage", "deleteMessages"):
            return CANT_DELETE
        return httpx.Response(400) if edits_fail and r.method.startswith("edit") else None

    s.w.tg_script = script
    s.cycle()
    assert only("deleteMessages", sent)  # tried as a batch first, refused, then one by one
    assert {json_of(r)["message_id"] for r in only("deleteMessage", sent)} == ids
    captions = only("editMessageCaption", sent)
    texts = only("editMessageText", sent)
    assert len(captions) == 5 and len(texts) == 1
    assert all(json_of(r)["caption"] == STALE for r in captions)
    assert json_of(texts[0])["text"] == STALE
    rec = s.rec()
    assert s.rows() == [] and not rec.notified and rec.matched is False
    prog = s.store.posts.progress(post_key("rad", s.ad))
    assert prog.album_sent is False and prog.chunks_sent == 0 and rec.watched


def test_undeletable_surplus_chunk_is_edited_to_a_dash_and_the_update_carries_on(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, desc=LONG)
    s.cycle()
    s.set(photos=[0, 1, 2, 3, 4])
    s.watch()
    s.cycle()
    chunks = s.rows("desc")
    assert len(chunks) == 3 and len(s.rows("extra")) == 2
    s.set(desc="Kurz", photos=[0, 1])
    sent: list[Any] = []

    def script(r: Any, _: int) -> httpx.Response | None:
        sent.append(r)
        return CANT_DELETE if r.method == "deleteMessage" else None

    s.w.tg_script = script
    s.cycle()
    dashes = [r for r in only("editMessageText", sent) if json_of(r)["text"] == "–"]
    assert {json_of(r)["message_id"] for r in dashes} == {c.message_id for c in chunks[1:]}
    assert len(only("deleteMessage", sent)) == 1 + 2 + 2  # slot 2, two chunks, two extras
    assert [m.pos for m in s.rows("desc")] == [0] and s.rows("extra") == []
    assert [m.pos for m in s.rows("album")] == [0, 1]
    assert s.rec().notified
    count = len(s.w.sent)
    s.cycle()
    assert len(s.w.sent) == count  # nothing is retried forever


# 2. challenge pages behind a redirect
def test_challenge_page_reached_by_redirect_is_blocked_not_gone():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.startswith("/s-anzeige/"):
            return httpx.Response(301, headers={"location": "/captcha/check"})
        return httpx.Response(200, text=fixture_text("captcha.html"))

    ka = KaClient(
        httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True),
        lambda s: None, random.Random(1),
    )
    with pytest.raises(Blocked):
        ka.get_listing_page("https://www.kleinanzeigen.de/s-anzeige/x/1-2-3")


def test_followed_redirect_to_a_normal_page_is_still_gone():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.startswith("/s-anzeige/"):
            return httpx.Response(301, headers={"location": "/s-fahrraeder/sachsen/c217l3799"})
        return httpx.Response(200, text="<html><body>Fahrräder</body></html>")

    ka = KaClient(
        httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True),
        lambda s: None, random.Random(1),
    )
    with pytest.raises(ListingGone):
        ka.get_listing_page("https://www.kleinanzeigen.de/s-anzeige/x/1-2-3")


# 3. notified, but nothing mapped
def test_notified_listing_without_mapped_messages_is_posted_fresh_when_it_matches(scene: Scene):
    scene.watch()
    scene.store.posts.delete_messages(post_key("rad", scene.ad))  # e.g. the user deleted the post by hand
    n = len(scene.w.sent)
    scene.cycle()
    assert methods(scene.since(n)) == ["sendMediaGroup", "sendMessage"]
    assert len(scene.rows()) == 4 and scene.rec().notified and scene.rec().watched


def test_a_leftover_buttons_row_does_not_keep_a_deleted_post_from_being_posted_again(scene: Scene):
    from tgpost import SentMessage
    scene.watch()
    key = post_key("rad", scene.ad)
    chat = scene.store.posts.chat_of(key)
    assert chat is not None
    scene.store.posts.delete_messages(key)  # the user deleted the Post by hand ...
    scene.store.posts.add_messages(key, [SentMessage(chat, 9999, "buttons", 0, None, "⬆")])
    n = len(scene.w.sent)
    scene.cycle()  # ... only its button message is left
    assert methods(scene.since(n)) == ["sendMediaGroup", "sendMessage"]
    assert scene.store.posts.is_posted(key) and scene.rec().notified


def test_notified_listing_without_mapped_messages_is_reset_when_it_stops_matching(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, match={"none": ["defekt"]})
    s.cycle()
    s.watch()
    store.posts.delete_messages(post_key("rad", s.ad))
    s.set(desc="defekt")
    n = len(s.w.sent)
    s.cycle()
    rec = s.rec()
    assert s.since(n) == [] and not rec.notified and rec.matched is False
    prog = s.store.posts.progress(post_key("rad", s.ad))
    assert prog.album_sent is False and prog.chunks_sent == 0 and rec.watched
    s.set(desc="Wieder gut")
    s.cycle()
    assert len(s.rows()) == 4 and s.rec().notified


# 4. hearts per user
def test_one_user_removing_a_heart_does_not_unwatch_while_another_still_hearts(scene: Scene):
    scene.heart(user=1)
    scene.heart(user=2)
    scene.cycle()
    scene.heart(on=False, user=1)
    scene.cycle()
    assert scene.rec().watched
    scene.heart(on=False, user=2)
    scene.cycle()
    assert not scene.rec().watched


def test_the_same_users_heart_counts_once_and_anonymous_actors_are_told_apart(scene: Scene):
    row = scene.first()
    scene.heart(user=1)
    scene.heart(user=1)
    scene.heart(on=False, user=1)
    scene.cycle()
    assert not scene.rec().watched
    heart = [{"type": "emoji", "emoji": "❤"}]
    for actor in (-100, -200):  # anonymous admins react as their chat
        scene.w.queue_update({"message_reaction": {
            "chat": {"id": row.chat_id}, "message_id": row.message_id, "actor_chat": {"id": actor},
            "old_reaction": [], "new_reaction": heart,
        }})
    scene.w.queue_update({"message_reaction": {
        "chat": {"id": row.chat_id}, "message_id": row.message_id, "actor_chat": {"id": -100},
        "old_reaction": heart, "new_reaction": [],
    }})
    scene.cycle()
    assert scene.rec().watched


# 5. drain everything
def test_every_pending_update_is_drained_not_just_the_first_hundred(scene: Scene):
    for i in range(130):
        scene.w.heart(CHAT, 900000 + i)
    scene.heart()  # the 131st update
    scene.cycle()
    assert scene.rec().watched
    polls = [q for q in scene.w.queries if q.method == "getUpdates"]
    assert len(polls) >= 3 and all(json_of(q)["timeout"] == 0 for q in polls)


# 6. offsets
def _forward_update(channel_msg: int, group_msg: int) -> dict[str, Any]:
    return {"message": {
        "message_id": group_msg, "chat": {"id": GROUP}, "is_automatic_forward": True,
        "forward_origin": {"type": "channel", "chat": {"id": CHANNEL}, "message_id": channel_msg},
    }}


def _poster(scene: Scene) -> Poster:
    ka = KaClient(scene.w.client, scene.clock.sleep, random.Random(1))
    return make_poster(scene.w.client, TOKEN, scene.clock.sleep, ka, scene.clock, scene.store)


def test_an_update_is_confirmed_only_after_it_was_recorded(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
):
    scene.w.queue_update(_forward_update(7, 70))
    poster = _poster(scene)
    real = scene.store.posts.save_forward
    calls: list[int] = []

    def flaky(*args: int) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        real(*args)

    monkeypatch.setattr(scene.store.posts, "save_forward", flaky)
    with pytest.raises(sqlite3.OperationalError):
        poster.poll_reactions()
    assert scene.store.posts.get_forward(CHANNEL, 7) is None
    poster.poll_reactions()  # Telegram redelivers it: the offset did not move past it
    assert scene.store.posts.get_forward(CHANNEL, 7) == (GROUP, 70)
    poster.poll_reactions()
    assert scene.w.last_offset > 100 and scene.w._updates == []


def test_a_malformed_update_is_skipped_and_cannot_block_the_queue(scene: Scene):
    scene.w.queue_update({"message_reaction": {"message_id": 5, "new_reaction": []}})  # no chat
    scene.w.queue_update(_forward_update(8, 80))
    poster = _poster(scene)
    poster.poll_reactions()
    assert scene.store.posts.get_forward(CHANNEL, 8) == (GROUP, 80)
    assert scene.w._updates == []  # both confirmed on the final empty poll


# 7. forwards in the discussion group
def _forward_ids(s: Scene, rows: list[SentMessage]) -> set[int]:
    return {s.w.forwards[(CHANNEL, m.message_id)] for m in rows}


def test_deleting_a_channel_post_also_deletes_its_forward_in_the_discussion_group(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, comments=True, match={"none": ["defekt"]})
    s.cycle()
    s.watch()
    album, desc = s.rows("album"), s.rows("desc")
    forwards = _forward_ids(s, album)
    n = len(s.w.sent)
    s.set(desc="defekt")
    s.cycle()
    deleted = set(deleted_messages(s.since(n)))
    assert deleted == (
        {(CHANNEL, m.message_id) for m in album}
        | {(GROUP, f) for f in forwards}
        | {(GROUP, m.message_id) for m in desc}
    )
    assert s.rows() == []
    assert all(store.posts.get_forward(CHANNEL, m.message_id) is None for m in album)


def test_shrinking_the_album_deletes_the_forwards_of_the_removed_slots(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, comments=True)
    s.cycle()
    s.watch()
    gone = s.rows("album")[1:]
    forwards = _forward_ids(s, gone)
    n = len(s.w.sent)
    s.set(photos=[0])
    s.cycle()
    deleted = {(json_of(r)["chat_id"], json_of(r)["message_id"]) for r in s.since(n)}
    assert deleted == {(CHANNEL, m.message_id) for m in gone} | {(GROUP, f) for f in forwards}


@pytest.mark.parametrize("answer", [NOT_FOUND, CANT_DELETE])
def test_forward_that_cannot_be_deleted_is_ignored(store: Store, clock: FakeClock, answer: Any):
    s = Scene(store, clock, comments=True, match={"none": ["defekt"]})
    s.cycle()
    s.watch()
    forwards = _forward_ids(s, s.rows("album"))
    s.set(desc="defekt")
    tried: set[int] = set()

    def script(r: Any, _: int) -> httpx.Response | None:
        if r.method in ("deleteMessage", "deleteMessages") and json_of(r)["chat_id"] == GROUP:
            if r.method == "deleteMessages":  # refused as a batch: the forwards go one by one
                return httpx.Response(400)
            if json_of(r)["message_id"] in forwards:
                tried.add(json_of(r)["message_id"])
                return answer  # type: ignore[no-any-return]
        return None

    s.w.tg_script = script
    s.cycle()
    assert tried == forwards  # attempted, and the failure did not stop the delete
    assert s.rows() == [] and not s.rec().notified


# 8. partial sends that stop matching
def test_partial_send_of_a_listing_that_stops_matching_is_deleted(store: Store, clock: FakeClock):
    s = Scene(store, clock, match={"none": ["defekt"]})
    s.w.tg_script = lambda r, _: httpx.Response(400) if r.method == "sendMessage" else None
    s.cycle()
    assert [m.role for m in s.rows()] == ["album"] * 3 and not s.rec().notified
    ids = {m.message_id for m in s.rows()}
    s.heart()
    s.cycle()
    assert s.rec().watched
    s.set(desc="defekt")
    n = len(s.w.sent)
    s.cycle()
    assert {m for _, m in deleted_messages(s.since(n))} == ids
    rec = s.rec()
    assert s.rows() == [] and rec.matched is False and not rec.notified
    prog = s.store.posts.progress(post_key("rad", s.ad))
    assert prog.album_sent is False and prog.chunks_sent == 0


# 9. extra photos stay behind the description
def _grow(store: Store, clock: FakeClock, comments: bool) -> Scene:
    s = Scene(store, clock, comments=comments)
    s.cycle()
    s.watch()
    s.set(photos=[0, 1, 2, 3, 4])
    s.cycle()
    assert len(s.rows("extra")) == 2
    return s


def test_growing_description_moves_extra_photos_behind_the_new_chunks(
    store: Store, clock: FakeClock
):
    s = _grow(store, clock, comments=False)
    old_extras = s.rows("extra")
    slot0 = s.rows("album")[0]
    n = len(s.w.sent)
    s.set(desc=LONG)
    s.cycle()
    sent = s.since(n)
    assert methods(sent) == [
        "editMessageText", "deleteMessage", "deleteMessage",
        "sendMessage", "sendMessage", "sendMediaGroup",
    ]
    assert {json_of(r)["message_id"] for r in only("deleteMessage", sent)} == {
        m.message_id for m in old_extras}
    resent = sent[-1]
    assert len(resent.media) == 2 and resent.chat_id == str(CHAT)
    assert json.loads(resent.fields["reply_parameters"]) == {"message_id": slot0.message_id}
    desc, extras = s.rows("desc"), s.rows("extra")
    assert [m.pos for m in desc] == [0, 1, 2] and [m.pos for m in extras] == [0, 1]
    assert [m.photo_url for m in extras] == [photo_url(3), photo_url(4)]
    assert min(m.message_id for m in extras) > max(m.message_id for m in desc)
    assert not {m.message_id for m in old_extras} & {m.message_id for m in extras}
    count = len(s.w.sent)
    s.cycle()
    assert len(s.w.sent) == count


def test_photo_changes_of_the_same_cycle_apply_to_the_resent_extras_only(
    store: Store, clock: FakeClock
):
    s = _grow(store, clock, comments=False)
    n = len(s.w.sent)
    s.set(desc=LONG, photos=[0, 1, 2, 3, 8, 5, 6])
    s.cycle()
    sent = s.since(n)
    assert methods(sent) == [
        "editMessageText", "deleteMessage", "deleteMessage",
        "sendMessage", "sendMessage", "sendMediaGroup",
    ]
    assert len(sent[-1].media) == 4  # the whole set once: no edit, no second send
    assert [m.photo_url for m in s.rows("extra")] == [photo_url(i) for i in (3, 8, 5, 6)]
    assert [m.pos for m in s.rows("extra")] == [0, 1, 2, 3]


def test_comments_mode_extras_are_resent_into_the_thread_after_the_new_chunks(
    store: Store, clock: FakeClock
):
    s = _grow(store, clock, comments=True)
    n = len(s.w.sent)
    s.set(desc=LONG)
    s.cycle()
    sent = s.since(n)
    assert methods(sent) == [
        "editMessageText", "deleteMessage", "deleteMessage",
        "sendMessage", "sendMessage", "sendMediaGroup",
    ]
    assert all(json_of(r)["chat_id"] == GROUP for r in sent[:-1])
    forward = s.w.forwards[(CHANNEL, s.rows("album")[0].message_id)]
    assert sent[-1].chat_id == str(GROUP)
    assert json.loads(sent[-1].fields["reply_parameters"]) == {"message_id": forward}
    desc, extras = s.rows("desc"), s.rows("extra")
    assert {m.chat_id for m in desc + extras} == {GROUP}
    assert min(m.message_id for m in extras) > max(m.message_id for m in desc)


def test_growing_description_without_extras_does_not_touch_the_photos(scene: Scene):
    scene.watch()
    n = len(scene.w.sent)
    scene.set(desc=LONG)
    scene.cycle()
    sent = scene.since(n)
    assert methods(sent) == ["editMessageText", "sendMessage", "sendMessage"]
    assert scene.rows("extra") == [] and len(scene.rows("album")) == 3


# ---- late photos end up in one post ---------------------------------------------------------
def extra_urls(s: Scene) -> list[str | None]:
    return [m.photo_url for m in s.rows("extra")]


def test_late_photos_are_merged_into_one_album_over_several_polls(scene: Scene):
    scene.watch()
    scene.watch()
    scene.set(photos=[0, 1, 2, 3])
    scene.cycle()
    first = scene.rows("extra")
    n = len(scene.w.sent)
    scene.set(photos=[0, 1, 2, 3, 4])
    scene.cycle()
    sent = scene.since(n)
    assert methods(sent) == ["deleteMessage", "sendMediaGroup"]
    assert json_of(sent[0])["message_id"] == first[0].message_id
    assert len(sent[1].media) == 2
    assert json.loads(sent[1].fields["reply_parameters"]) == {
        "message_id": scene.rows("album")[0].message_id}
    n = len(scene.w.sent)
    scene.set(photos=[0, 1, 2, 3, 4, 5])
    scene.cycle()
    sent = scene.since(n)
    assert methods(sent) == ["deleteMessage"] * 2 + ["sendMediaGroup"]
    assert len(sent[-1].media) == 3
    assert [m.pos for m in scene.rows("extra")] == [0, 1, 2]
    assert extra_urls(scene) == [photo_url(i) for i in (3, 4, 5)]
    n = len(scene.w.sent)
    scene.cycle()  # idle
    assert scene.since(n) == []


def test_late_photos_merge_in_comments_mode_in_the_thread(store: Store, clock: FakeClock):
    s = Scene(store, clock, comments=True)
    s.cycle()
    s.watch()
    s.set(photos=[0, 1, 2, 3])
    s.cycle()
    n = len(s.w.sent)
    s.set(photos=[0, 1, 2, 3, 4])
    s.cycle()
    sent = s.since(n)
    forward = s.w.forwards[(CHANNEL, s.rows("album")[0].message_id)]
    assert methods(sent) == ["deleteMessage", "sendMediaGroup"]
    assert sent[0].chat_id == GROUP and sent[1].chat_id == str(GROUP)
    assert json.loads(sent[1].fields["reply_parameters"]) == {"message_id": forward}
    assert {m.chat_id for m in s.rows("extra")} == {GROUP} and len(s.rows("extra")) == 2


def test_text_only_post_merges_late_photos(store: Store, clock: FakeClock):
    s = Scene(store, clock, comments=True, photos=[])
    s.cycle()
    s.watch()
    s.set(photos=[0])
    s.cycle()
    s.set(photos=[0, 1])
    n = len(s.w.sent)
    s.cycle()
    sent = s.since(n)
    assert methods(sent) == ["deleteMessage", "sendMediaGroup"]
    assert len(s.rows("extra")) == 2


def test_a_full_group_of_ten_is_left_alone(store: Store, clock: FakeClock):
    s = Scene(store, clock, photos=list(range(13)))
    s.cycle()
    s.watch()
    full = [m.message_id for m in s.rows("extra")]
    assert len(full) == 3
    s.set(photos=list(range(20)))  # 10 album + 10 extras: the 3 old ones merge into the new 7
    n = len(s.w.sent)
    s.cycle()
    assert methods(s.since(n)) == ["deleteMessage"] * 3 + ["sendMediaGroup"]
    s.set(photos=list(range(21)))  # now a full group of ten exists
    n = len(s.w.sent)
    s.cycle()
    assert methods(s.since(n)) == ["sendPhoto"]
    assert [m.pos for m in s.rows("extra")] == list(range(11))


def test_nine_old_extras_become_ten_plus_two(store: Store, clock: FakeClock):
    s = Scene(store, clock, photos=list(range(19)))
    s.cycle()
    s.watch()
    s.set(photos=list(range(22)))
    n = len(s.w.sent)
    s.cycle()
    sent = s.since(n)
    assert methods(sent) == ["deleteMessage"] * 9 + ["sendMediaGroup", "sendMediaGroup"]
    assert [len(r.media) for r in sent[9:]] == [10, 2]
    assert [m.pos for m in s.rows("extra")] == list(range(12))


def test_undeletable_tail_is_kept_and_nothing_is_duplicated(scene: Scene):
    scene.watch()
    scene.set(photos=[0, 1, 2, 3, 4, 5])
    scene.cycle()
    scene.w.tg_script = lambda r, n: CANT_DELETE if r.method == "deleteMessage" else None
    scene.set(photos=[0, 1, 2, 3, 4, 5, 6])
    n = len(scene.w.sent)
    scene.cycle()
    assert methods(scene.since(n)) == ["sendPhoto"]  # nothing could be merged
    assert extra_urls(scene) == [photo_url(i) for i in range(3, 7)]
    assert [m.pos for m in scene.rows("extra")] == [0, 1, 2, 3]


def test_only_the_older_messages_of_the_tail_survive(scene: Scene):
    scene.watch()
    scene.set(photos=[0, 1, 2, 3, 4, 5])
    scene.cycle()
    old = scene.rows("extra")
    keep = {old[0].message_id, old[1].message_id}
    scene.w.tg_script = lambda r, n: (
        CANT_DELETE if r.method == "deleteMessage" and r.json["message_id"] in keep else None)
    scene.set(photos=[0, 1, 2, 3, 9, 5, 6])  # slot 1 changed (survivor: edited in place)
    n = len(scene.w.sent)
    scene.cycle()
    sent = scene.since(n)
    assert methods(sent).count("editMessageMedia") == 1
    assert sent[-1].method == "sendMediaGroup" and len(sent[-1].media) == 2
    assert methods(sent).count("deleteMessage") == 1  # the refused one is not logged as sent
    assert extra_urls(scene) == [photo_url(i) for i in (3, 9, 5, 6)]
    assert [m.pos for m in scene.rows("extra")] == [0, 1, 2, 3]


def test_a_failed_download_deletes_nothing_and_is_retried(scene: Scene):
    scene.watch()
    scene.set(photos=[0, 1, 2, 3])
    scene.cycle()
    orig = scene.w._handle
    scene.set(photos=[0, 1, 2, 3, 4])
    scene.w.client = httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(500) if r.url.host == "img.kleinanzeigen.de" else orig(r)
        ), follow_redirects=True,
    )
    n = len(scene.w.sent)
    scene.cycle()
    assert scene.since(n) == [] and len(scene.rows("extra")) == 1
    scene.w.client = httpx.Client(transport=httpx.MockTransport(orig), follow_redirects=True)
    scene.cycle()
    assert methods(scene.since(n)) == ["deleteMessage", "sendMediaGroup"]
    assert len(scene.rows("extra")) == 2


def test_a_failed_send_after_the_delete_recovers_with_one_album(scene: Scene):
    scene.watch()
    scene.set(photos=[0, 1, 2, 3])
    scene.cycle()
    scene.set(photos=[0, 1, 2, 3, 4, 5])
    scene.w.tg_script = lambda r, n: httpx.Response(400) if r.method == "sendMediaGroup" else None
    scene.cycle()
    assert scene.rows("extra") == []
    scene.w.tg_script = lambda r, n: None
    n = len(scene.w.sent)
    scene.cycle()
    assert methods(scene.since(n)) == ["sendMediaGroup"]
    assert [m.pos for m in scene.rows("extra")] == [0, 1, 2]
    n = len(scene.w.sent)
    scene.cycle()
    assert scene.since(n) == []


def test_a_changed_slot_is_not_edited_when_it_is_resent(scene: Scene):
    scene.watch()
    scene.set(photos=[0, 1, 2, 3, 4])
    scene.cycle()
    scene.set(photos=[0, 1, 2, 3, 9, 5])
    n = len(scene.w.sent)
    scene.cycle()
    assert "editMessageMedia" not in methods(scene.since(n))


def test_a_hearted_extra_keeps_the_listing_watched_when_resent(scene: Scene):
    scene.watch()
    scene.set(photos=[0, 1, 2, 3])
    scene.cycle()
    scene.heart(scene.rows("extra")[0])
    scene.cycle()
    assert scene.rec().watched
    scene.set(photos=[0, 1, 2, 3, 4])
    scene.cycle()
    assert scene.rec().watched and len(scene.rows("extra")) == 2


def test_old_separate_extras_are_not_merged_without_new_photos(scene: Scene):
    scene.watch()
    scene.set(photos=[0, 1, 2, 3, 4])
    scene.cycle()
    scene.set(photos=[0, 1, 2, 3, 4], desc="Erste Beschreibung")
    n = len(scene.w.sent)
    scene.cycle()
    assert scene.since(n) == []


# ---- resync_watched ------------------------------------------------------------------------
def _listing(store: Store, ad: str, watched: bool) -> None:
    store.save("rad", ad, teaser_hash="x", desc_hash="y", matched=True, notified=True)
    store.set_watched(ad, watched)


def test_resync_watched_hearted_row_makes_listing_watched(store: Store) -> None:
    _listing(store, "1", False)
    store.posts.add_messages(post_key("rad", "1"), [SentMessage(1, 10, "album", 0, "u", "t")])
    store.posts.set_hearted(1, 10, True)
    store.resync_watched()
    assert [r.ad_id for r in store.watched("rad")] == ["1"]


def test_resync_watched_unhearted_rows_unwatch_listing(store: Store) -> None:
    _listing(store, "1", True)
    store.posts.add_messages(post_key("rad", "1"), [SentMessage(1, 10, "album", 0, "u", "t")])
    store.resync_watched()
    assert store.watched("rad") == []


def test_resync_watched_keeps_watched_listing_without_message_rows(store: Store) -> None:
    _listing(store, "1", True)  # its Post was deleted: no map rows, but still watched
    store.resync_watched()
    assert [r.ad_id for r in store.watched("rad")] == ["1"]


def test_store_uses_wal_journal(db_path: Path) -> None:
    s = Store(db_path)
    assert s._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    s.close()
