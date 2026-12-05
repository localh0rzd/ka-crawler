"""Review round 1 of the Hearted chat (mydealz side)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import httpx
import pytest
from tgpost import HeartedCopies, Poster, copy_key
from tgpost.testing import FakeTelegram, TgRequest

from md_crawler.config import Config, Watch
from md_crawler.posting import SOURCE, post_key
from md_crawler.store import Store
from md_crawler.testing import FakeMydealz
from watchconfig import MatchRule

from .test_hearted_copy import HEARTED, heart, recheck, setup, to
from .test_recheck import DAY, HOUR, Wall, after, body, config, post_threads

NOT_AVAILABLE = "❌ Nicht mehr verfügbar"


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "state.db")


@pytest.fixture
def wall() -> Wall:
    return Wall()


def notices(tg: FakeTelegram, n: int = 0) -> list[TgRequest]:
    return [r for r in after(tg, n) if r.method == "sendMessage" and r.json
            and "reply_parameters" in r.json]


def two_watches() -> Config:
    cfg = config()
    return Config((*cfg.watches, Watch("zwei", cfg.watches[0].chat_id + 1, MatchRule(), True)),
                  recheck_interval=cfg.recheck_interval, expired_watch_days=cfg.expired_watch_days,
                  admin_chat_id=cfg.admin_chat_id)


def fail_edits(tg: FakeTelegram, chat: int | None = None) -> None:
    tg.tg_script = lambda r, n: (
        httpx.Response(500) if r.method.startswith("edit") and (chat is None or to(r, chat))
        else None)


# ---- 4: the gone notice is told once ------------------------------------------------------
def test_a_failed_marking_of_another_post_does_not_make_the_gone_notice_repeat(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = two_watches()
    post_threads(site, store, poster, cfg, 1, heart=False)
    heart(poster, store, "1", "all")
    wall.advance(HOUR)
    n = len(tg.sent)
    site.deleted.add("1")
    fail_edits(tg, cfg.watches[0].chat_id)  # the marking of the first Watch's Post fails
    recheck(site, store, poster, cfg, wall, chat=None)
    tg.tg_script = lambda r, k: None
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall, chat=None)
    assert len(notices(tg, n)) == 1
    assert store.followed_threads() == []


def test_a_failed_marking_of_the_notified_post_does_not_make_the_gone_notice_repeat(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1, heart=False)
    heart(poster, store, "1")
    wall.advance(HOUR)
    n = len(tg.sent)
    site.deleted.add("1")
    fail_edits(tg)
    recheck(site, store, poster, cfg, wall, chat=None)
    assert store.followed_threads() != []
    tg.tg_script = lambda r, k: None
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall, chat=None)
    assert len(notices(tg, n)) == 1
    assert store.followed_threads() == []


def test_a_failed_marking_of_the_copy_does_not_make_the_gone_notice_repeat(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall)
    recheck(site, store, poster, cfg, wall)
    wall.advance(HOUR)
    n = len(tg.sent)
    site.deleted.add("1")
    fail_edits(tg, HEARTED)
    recheck(site, store, poster, cfg, wall)
    assert store.followed_threads() != []
    tg.tg_script = lambda r, k: None
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert len(notices(tg, n)) == 1
    assert store.followed_threads() == []


def test_a_crash_after_marking_the_copy_does_not_make_the_gone_notice_repeat(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall,
    monkeypatch: pytest.MonkeyPatch,
):
    cfg = setup(site, store, poster, wall)
    recheck(site, store, poster, cfg, wall)
    wall.advance(HOUR)
    n = len(tg.sent)
    site.deleted.add("1")
    real = HeartedCopies.finish

    def crash(self: HeartedCopies, item_id: str, chat_id: int) -> None:
        raise RuntimeError("crash")

    monkeypatch.setattr(HeartedCopies, "finish", crash)
    with pytest.raises(RuntimeError):
        recheck(site, store, poster, cfg, wall)
    monkeypatch.setattr(HeartedCopies, "finish", real)
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert len(notices(tg, n)) == 1
    assert poster.store.copy(SOURCE, "1", HEARTED) is None
    assert store.followed_threads() == []


def test_the_gone_flag_is_added_to_an_older_state_file(tmp_path: Path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE md_hearted (thread_id TEXT PRIMARY KEY, hearted INTEGER NOT NULL, "
                "last_check REAL, expired_since REAL, stopped INTEGER NOT NULL DEFAULT 0, "
                "notice_price TEXT)")
    con.execute("INSERT INTO md_hearted (thread_id, hearted) VALUES ('1', 1)")
    con.commit()
    con.close()
    Store(path)
    con = sqlite3.connect(path)
    assert con.execute("SELECT gone_told FROM md_hearted").fetchall() == [(0,)]


# ---- 11: the copy of a gone Thread says "Nicht mehr verfügbar" ---------------------------------
@pytest.mark.parametrize("how", ["deleted", "expired"])
def test_the_copy_of_a_gone_thread_is_marked_nicht_mehr_verfuegbar(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall, how: str
):
    cfg = setup(site, store, poster, wall, config(expired_watch_days=2))
    recheck(site, store, poster, cfg, wall)
    if how == "expired":
        site.threads[0]["isExpired"] = True
        wall.advance(HOUR)
        recheck(site, store, poster, cfg, wall)
    copy_first = poster.store.messages(copy_key(SOURCE, "1", HEARTED))[0]
    n = len(tg.sent)
    if how == "deleted":
        site.deleted.add("1")
        wall.advance(HOUR)
    else:
        wall.advance(2 * DAY)
    recheck(site, store, poster, cfg, wall)
    marks = [body(r) for r in after(tg, n) if r.method.startswith("edit") and to(r, HEARTED)
             and body(r)["message_id"] == copy_first.message_id]
    assert marks and NOT_AVAILABLE in str(marks[-1].get("caption", marks[-1].get("text")))
    assert "Gelöscht" not in str(marks[-1]) and "Abgelaufen" not in str(marks[-1])


# ---- 10: a copy begun but not sent in full when the Thread goes ----------------------------------
def test_a_copy_begun_but_not_finished_is_ended_when_the_thread_is_gone(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall)
    site.threads[0]["description"] = "Beschreibung " * 5
    calls = {"n": 0}

    def fail_first_send(r: TgRequest, n: int) -> httpx.Response | None:
        if to(r, HEARTED) and r.method.startswith("send"):
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(400, json={"ok": False, "description": "boom"})
        return None

    tg.tg_script = fail_first_send
    try:
        recheck(site, store, poster, cfg, wall)
    except Exception:  # noqa: BLE001
        pass
    rec = poster.store.copy(SOURCE, "1", HEARTED)
    assert rec is not None and not rec.done
    tg.tg_script = lambda r, n: None
    n = len(tg.sent)
    site.deleted.add("1")
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert poster.store.copy(SOURCE, "1", HEARTED) is None
    assert poster.store.messages(copy_key(SOURCE, "1", HEARTED)) == []
    assert len(notices(tg, n)) == 1  # told to the original
    assert store.followed_threads() == []


def test_a_copy_whose_originals_left_the_map_is_still_kept_up_to_date(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = setup(site, store, poster, wall)
    recheck(site, store, poster, cfg, wall)
    poster.store.delete_messages(post_key("all", "1"))  # e.g. found deleted by hand
    n = len(tg.sent)
    site.threads[0].update(title="Neuer Titel", price=9.99)
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert any(r.method.startswith("edit") and to(r, HEARTED) for r in after(tg, n))
    assert len(notices(tg, n)) == 1
