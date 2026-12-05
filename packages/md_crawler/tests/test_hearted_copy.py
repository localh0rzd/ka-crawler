"""The Hearted copy of a Thread: a heart sends one full copy to the Hearted chat, the original
gets a marker, and from then on only the copy is edited and told about changes."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from tgpost import COPY_MARKER, Poster, copy_key
from tgpost.testing import FakeTelegram, TgRequest

from md_crawler.config import Config
from md_crawler.cycle import run_recheck
from md_crawler.posting import SOURCE, post_key
from md_crawler.store import Store
from md_crawler.testing import FakeMydealz

from .test_recheck import DAY, GONE_NOTICE, HOUR, Wall, after, body, config, post_threads

HEARTED = -1003333333333


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "state.db")


@pytest.fixture
def wall() -> Wall:
    return Wall()


def to(r: TgRequest, chat: int) -> bool:
    return str(r.chat_id) == str(chat)


def heart(poster: Poster, store: Store, thread: str, watch: str = "all") -> None:
    """The user hearts the Post: its message carries the heart and the Thread is Hearted."""
    first = poster.store.messages(post_key(watch, thread))[0]
    poster.store.set_hearted(first.chat_id, first.message_id, True)
    store.on_hearted(post_key(watch, thread), True)


def recheck(site: FakeMydealz, store: Store, poster: Poster, cfg: Config, wall: Wall,
            chat: int | None = HEARTED) -> None:
    run_recheck(cfg, store, site.client, poster=poster, now=wall, sleep=lambda s: None,
                hearted_chat=lambda: chat)


def setup(site: FakeMydealz, store: Store, poster: Poster, wall: Wall, cfg: Config | None = None):
    cfg = cfg or config()
    post_threads(site, store, poster, cfg, 1, heart=False)
    heart(poster, store, "1")
    return cfg


def copy_sends(tg: FakeTelegram, n: int = 0) -> list[TgRequest]:
    return [r for r in after(tg, n) if to(r, HEARTED) and r.method.startswith("send")]


def test_hearting_sends_one_copy_and_marks_the_original(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall)
    original = poster.store.messages(post_key("all", "1"))[0]
    n = len(tg.sent)
    recheck(site, store, poster, cfg, wall)
    assert copy_sends(tg, n)
    rows = poster.store.messages(copy_key(SOURCE, "1", HEARTED))
    assert rows and all(to_row.chat_id == HEARTED for to_row in rows)
    marked = [r for r in after(tg, n) if r.method.startswith("edit")
              and to(r, original.chat_id) and r.json and r.json["message_id"] == original.message_id]
    assert len(marked) == 1
    text = str(marked[0].json.get("caption") or marked[0].json.get("text"))  # type: ignore[union-attr]
    assert text.startswith(f"{COPY_MARKER} https://t.me/c/{str(HEARTED)[4:]}/{rows[0].message_id}")
    # nothing is sent a second time
    m = len(tg.sent)
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert copy_sends(tg, m) == []


def test_after_the_copy_only_the_copy_is_edited_and_told(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall)
    recheck(site, store, poster, cfg, wall)
    original = poster.store.messages(post_key("all", "1"))[0]
    copy_first = poster.store.messages(copy_key(SOURCE, "1", HEARTED))[0]
    n = len(tg.sent)
    wall.advance(HOUR)
    site.threads[0].update(title="Neuer Titel", price=9.99)
    recheck(site, store, poster, cfg, wall)
    sent = after(tg, n)
    assert not [r for r in sent if to(r, original.chat_id) and r.json
                and r.json.get("message_id") == original.message_id]
    assert any(r.method.startswith("edit") and to(r, HEARTED) for r in sent)
    [notice] = [r for r in sent if r.method == "sendMessage" and r.json
                and "reply_parameters" in r.json]
    assert to(notice, HEARTED)
    assert body(notice)["reply_parameters"]["message_id"] == copy_first.message_id
    assert body(notice)["text"] == "Neuer Titel\n💶 19,99 € → 9,99 €"


def test_a_second_watchs_post_of_the_thread_adds_its_watch_to_the_one_copy(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    from md_crawler.config import Watch
    from watchconfig import MatchRule

    cfg = config()
    cfg = Config((*cfg.watches, Watch("zwei", cfg.watches[0].chat_id + 1, MatchRule(), True)),
                 recheck_interval=cfg.recheck_interval, expired_watch_days=cfg.expired_watch_days,
                 admin_chat_id=cfg.admin_chat_id)
    post_threads(site, store, poster, cfg, 1, heart=False)
    heart(poster, store, "1", "all")
    recheck(site, store, poster, cfg, wall)
    n = len(tg.sent)
    heart(poster, store, "1", "zwei")
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert copy_sends(tg, n) == []  # no second copy
    rec = poster.store.copy(SOURCE, "1", HEARTED)
    assert rec is not None and sorted(rec.watches) == ["all", "zwei"]
    for watch in ("all", "zwei"):
        first = poster.store.messages(post_key(watch, "1"))[0]
        assert any(r.method.startswith("edit") and to(r, first.chat_id) for r in tg.sent)


def test_a_thread_gone_is_told_to_the_copy_and_marks_it(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall, config(expired_watch_days=2))
    site.threads[0]["isExpired"] = True
    recheck(site, store, poster, cfg, wall)
    copy_first = poster.store.messages(copy_key(SOURCE, "1", HEARTED))[0]
    n = len(tg.sent)
    wall.advance(2 * DAY)
    recheck(site, store, poster, cfg, wall)
    [notice] = [r for r in after(tg, n) if r.method == "sendMessage" and r.json
                and "reply_parameters" in r.json]
    assert to(notice, HEARTED)
    assert body(notice)["reply_parameters"]["message_id"] == copy_first.message_id
    assert body(notice)["text"].endswith(GONE_NOTICE)


def test_a_crash_mid_copy_gives_neither_a_second_copy_nor_a_lost_one(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall)
    site.threads[0]["description"] = "Beschreibung " * 5
    calls = {"n": 0}

    def fail_second_send(r: TgRequest, n: int) -> httpx.Response | None:
        if to(r, HEARTED) and r.method.startswith("send"):
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(400, json={"ok": False, "description": "boom"})
        return None

    tg.tg_script = fail_second_send
    try:
        recheck(site, store, poster, cfg, wall)
    except Exception:  # noqa: BLE001
        pass
    rec = poster.store.copy(SOURCE, "1", HEARTED)
    assert rec is not None and not rec.done  # interrupted
    before = len(copy_sends(tg))
    tg.tg_script = lambda r, n: None
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    rec = poster.store.copy(SOURCE, "1", HEARTED)
    assert rec is not None and rec.done
    rows = poster.store.messages(copy_key(SOURCE, "1", HEARTED))
    ids = [m.message_id for m in rows]
    assert ids and len(ids) == len(set(ids))
    # the confirmed request was not repeated: every role/pos appears once
    assert len({(m.role, m.pos) for m in rows}) == len(rows)
    assert len(copy_sends(tg)) > before  # the rest was sent
    m = len(tg.sent)
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert copy_sends(tg, m) == []


def test_without_a_hearted_chat_the_posts_are_edited_as_before(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall)
    original = poster.store.messages(post_key("all", "1"))[0]
    n = len(tg.sent)
    site.threads[0].update(title="Neuer Titel")
    recheck(site, store, poster, cfg, wall, chat=None)
    assert poster.store.copy(SOURCE, "1", HEARTED) is None
    assert any(r.method.startswith("edit") and to(r, original.chat_id) for r in after(tg, n))


def deletes(tg: FakeTelegram, n: int = 0) -> list[int]:
    return sorted(int(r.json["message_id"]) for r in after(tg, n)  # type: ignore[index]
                  if r.method == "deleteMessage" and r.json)


def break_heart(poster: Poster, store: Store, message_id: int) -> None:
    """The user puts a 💔 on a message of the copy, as the Poster's reaction handling does."""
    stopped = poster.store.stop_copy(HEARTED, message_id)
    assert stopped is not None
    store.on_hearted(*stopped)


def test_a_broken_heart_on_the_copy_stops_following_and_deletes_it(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall)
    recheck(site, store, poster, cfg, wall)
    rows = poster.store.messages(copy_key(SOURCE, "1", HEARTED))
    n = len(tg.sent)
    break_heart(poster, store, rows[0].message_id)
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert deletes(tg, n) == sorted(r.message_id for r in rows)
    assert poster.store.copy(SOURCE, "1", HEARTED) is None
    assert poster.store.messages(copy_key(SOURCE, "1", HEARTED)) == []
    m = len(tg.sent)
    site.threads[0].update(title="Neuer Titel")
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert not [r for r in after(tg, m) if to(r, HEARTED)]


def test_taking_the_heart_off_the_original_stops_following_and_deletes_the_copy(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall)
    recheck(site, store, poster, cfg, wall)
    rows = poster.store.messages(copy_key(SOURCE, "1", HEARTED))
    first = poster.store.messages(post_key("all", "1"))[0]
    n = len(tg.sent)
    stopped = poster.store.set_hearted(first.chat_id, first.message_id, False)
    assert stopped is not None
    store.on_hearted(*stopped)
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert deletes(tg, n) == sorted(r.message_id for r in rows)
    assert poster.store.copy(SOURCE, "1", HEARTED) is None


def test_an_undeletable_copy_is_marked_dropped_and_never_touched_again(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall)
    recheck(site, store, poster, cfg, wall)
    rows = poster.store.messages(copy_key(SOURCE, "1", HEARTED))
    break_heart(poster, store, rows[0].message_id)

    def refuse(r: TgRequest, n: int) -> httpx.Response | None:
        if r.method == "deleteMessage":
            return httpx.Response(400, json={
                "ok": False, "description": "Bad Request: message can't be deleted"})
        return None

    tg.tg_script = refuse
    n = len(tg.sent)
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    marks = [r for r in after(tg, n) if r.method.startswith("edit") and to(r, HEARTED)]
    assert any("✖ Nicht mehr verfolgt" in str(r.json.get("caption") or r.json.get("text"))  # type: ignore[union-attr]
               for r in marks)
    assert poster.store.messages(copy_key(SOURCE, "1", HEARTED)) == []
    assert poster.store.copy(SOURCE, "1", HEARTED) is None
    m = len(tg.sent)
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert not [r for r in after(tg, m) if to(r, HEARTED)]


def test_a_gone_threads_copy_stays_marked_and_following_ends(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall, config(expired_watch_days=2))
    site.threads[0]["isExpired"] = True
    recheck(site, store, poster, cfg, wall)
    wall.advance(2 * DAY)
    recheck(site, store, poster, cfg, wall)
    assert poster.store.copy(SOURCE, "1", HEARTED) is None
    m = len(tg.sent)
    wall.advance(DAY)
    recheck(site, store, poster, cfg, wall)
    assert not [r for r in after(tg, m) if to(r, HEARTED)]


def test_hearting_again_after_a_stop_makes_a_new_copy(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall)
    recheck(site, store, poster, cfg, wall)
    old = [r.message_id for r in poster.store.messages(copy_key(SOURCE, "1", HEARTED))]
    break_heart(poster, store, old[0])
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    heart(poster, store, "1")
    n = len(tg.sent)
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    new = [r.message_id for r in poster.store.messages(copy_key(SOURCE, "1", HEARTED))]
    assert new and not set(new) & set(old)
    assert copy_sends(tg, n)


def test_a_copy_deleted_by_hand_is_replaced_at_the_next_sync(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall)
    recheck(site, store, poster, cfg, wall)
    old = [r.message_id for r in poster.store.messages(copy_key(SOURCE, "1", HEARTED))]

    def vanished(r: TgRequest, n: int) -> httpx.Response | None:
        if r.method.startswith("edit") and to(r, HEARTED):
            return httpx.Response(400, json={
                "ok": False, "description": "Bad Request: message to edit not found"})
        return None

    tg.tg_script = vanished
    site.threads[0].update(title="Neuer Titel")
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    tg.tg_script = lambda r, n: None
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    new = [r.message_id for r in poster.store.messages(copy_key(SOURCE, "1", HEARTED))]
    assert new and not set(new) & set(old)


# ---- setting, changing and unsetting the Hearted chat ----------------------------------------
OTHER = -1005555555555


def test_setting_the_chat_copies_the_hearted_threads_at_the_next_pass_even_if_not_due(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1, 2, heart=False)
    heart(poster, store, "1")
    heart(poster, store, "2")
    recheck(site, store, poster, cfg, wall, chat=None)  # checked, not due again for an hour
    n = len(tg.sent)
    recheck(site, store, poster, cfg, wall, chat=HEARTED)  # the chat is set: no time has passed
    assert poster.store.messages(copy_key(SOURCE, "1", HEARTED))
    assert poster.store.messages(copy_key(SOURCE, "2", HEARTED))
    m = len(tg.sent)
    recheck(site, store, poster, cfg, wall, chat=HEARTED)
    assert copy_sends(tg, m) == []  # nothing is copied twice
    assert copy_sends(tg, n)


def test_a_restart_midway_through_the_backfill_makes_no_duplicates(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1, 2, heart=False)
    heart(poster, store, "1")
    heart(poster, store, "2")
    recheck(site, store, poster, cfg, wall, chat=None)
    calls = {"n": 0}

    def fail_from_the_second(r: TgRequest, n: int) -> httpx.Response | None:
        if r.method.startswith("send") and to(r, HEARTED):
            calls["n"] += 1
            if calls["n"] >= 2:
                return httpx.Response(400, json={"ok": False, "description": "boom"})
        return None

    tg.tg_script = fail_from_the_second
    recheck(site, store, poster, cfg, wall)
    tg.tg_script = lambda r, n: None
    recheck(site, store, poster, cfg, wall)  # the restart: no time has passed
    for thread in ("1", "2"):
        rec = poster.store.copy(SOURCE, thread, HEARTED)
        assert rec is not None and rec.done
        rows = poster.store.messages(copy_key(SOURCE, thread, HEARTED))
        assert len({(m.role, m.pos) for m in rows}) == len(rows)
    m = len(tg.sent)
    recheck(site, store, poster, cfg, wall)
    assert copy_sends(tg, m) == []


def test_changing_the_chat_copies_into_the_new_one_and_leaves_the_old_copy_alone(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall)
    recheck(site, store, poster, cfg, wall)
    old = poster.store.messages(copy_key(SOURCE, "1", HEARTED))
    assert old
    n = len(tg.sent)
    recheck(site, store, poster, cfg, wall, chat=OTHER)
    assert poster.store.messages(copy_key(SOURCE, "1", OTHER))
    assert [r for r in after(tg, n) if to(r, HEARTED)] == []
    m = len(tg.sent)
    wall.advance(HOUR)
    site.threads[0].update(title="Neuer Titel", price=9.99)
    recheck(site, store, poster, cfg, wall, chat=OTHER)
    sent = after(tg, m)
    assert [r for r in sent if to(r, HEARTED)] == []  # not edited, deleted or replied to
    assert any(r.method.startswith("edit") and to(r, OTHER) for r in sent)
    assert any(r.method == "sendMessage" and to(r, OTHER) and r.json
               and "reply_parameters" in r.json for r in sent)
    assert poster.store.messages(copy_key(SOURCE, "1", HEARTED)) == old


def test_unsetting_the_chat_sends_the_notice_as_a_reply_to_the_original(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall)
    recheck(site, store, poster, cfg, wall)
    original = poster.store.messages(post_key("all", "1"))[0]
    n = len(tg.sent)
    wall.advance(HOUR)
    site.threads[0].update(title="Neuer Titel", price=9.99)
    recheck(site, store, poster, cfg, wall, chat=None)
    sent = after(tg, n)
    assert [r for r in sent if to(r, HEARTED)] == []
    [notice] = [r for r in sent if r.method == "sendMessage" and r.json
                and "reply_parameters" in r.json]
    assert to(notice, original.chat_id)
