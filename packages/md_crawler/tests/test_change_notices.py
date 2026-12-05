"""Change notices on Hearted Threads: a price change, Expired on or off and gone are told in a
new message that replies to the Post; Temperature and every other change are only edited in."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from tgpost import Poster
from tgpost.testing import FakeTelegram

from md_crawler.posting import post_key
from md_crawler.store import Store
from md_crawler.testing import FakeMydealz

from .test_recheck import (
    AVAILABLE_AGAIN, DAY, EXPIRED, GONE_NOTICE, HOUR, Wall, after, body, config, post_threads,
    recheck,
)


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "state.db")


@pytest.fixture
def wall() -> Wall:
    return Wall()


def notices(tg: FakeTelegram, n: int) -> list[str]:
    return [str(body(r)["text"]) for r in after(tg, n)
            if r.method == "sendMessage" and "reply_parameters" in body(r)]


def test_a_price_drop_and_a_price_rise_each_send_one_reply_to_the_post(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    first = poster.store.messages(post_key("all", "1"))[0]
    n = len(tg.sent)
    site.threads[0]["price"] = 9.99
    recheck(site, store, poster, cfg, wall)
    [reply] = [r for r in after(tg, n) if r.method == "sendMessage"]
    assert body(reply)["text"] == "Ein Deal\n💶 19,99 € → 9,99 €"
    assert body(reply)["reply_parameters"] == {"message_id": first.message_id}
    wall.advance(HOUR)
    site.threads[0]["price"] = 24.5
    recheck(site, store, poster, cfg, wall)
    assert notices(tg, n) == ["Ein Deal\n💶 19,99 € → 9,99 €", "Ein Deal\n💶 9,99 € → 24,50 €"]
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert len(notices(tg, n)) == 2  # told once


def test_price_and_expired_in_one_recheck_give_one_notice_listing_both(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    site.threads[0].update(price=9.99, isExpired=True)
    recheck(site, store, poster, cfg, wall)
    assert notices(tg, n) == [f"Ein Deal\n💶 19,99 € → 9,99 €\n{EXPIRED}"]


def test_a_temperature_title_or_description_change_sends_no_notice(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    site.threads[0].update(temperature=500, title="Anderer Titel")
    recheck(site, store, poster, cfg, wall)
    assert len(after(tg, n)) > 0 and notices(tg, n) == []  # edited, not told


def test_a_thread_expired_for_the_watch_period_counts_as_gone(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config(expired_watch_days=2)
    post_threads(site, store, poster, cfg, 1)
    site.threads[0]["isExpired"] = True
    recheck(site, store, poster, cfg, wall)
    n = len(tg.sent)
    wall.advance(2 * DAY)
    recheck(site, store, poster, cfg, wall)
    assert notices(tg, n) == [f"Ein Deal\n{GONE_NOTICE}"]
    assert poster.store.messages(post_key("all", "1")) == []
    assert not store.due_rechecks(wall.now + 99 * DAY, HOUR, 10)


def test_a_notice_that_could_not_be_sent_is_sent_at_the_next_recheck(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = config()
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    site.threads[0]["price"] = 9.99
    tg.tg_script = lambda r, k: (
        httpx.Response(400, json={"ok": False, "description": "Bad Request: nope"})
        if r.method == "sendMessage" else None)
    report = recheck(site, store, poster, cfg, wall)
    assert len(report.errors) == 1 and notices(tg, n) == []
    tg.tg_script = lambda r, k: None
    wall.advance(HOUR)
    recheck(site, store, poster, cfg, wall)
    assert notices(tg, n) == ["Ein Deal\n💶 19,99 € → 9,99 €"]


class TestRestart:
    def test_the_first_recheck_after_a_restart_tells_nothing_told_before(
        self, site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall,
        tmp_path: Path,
    ):
        cfg = config()
        post_threads(site, store, poster, cfg, 1)
        site.threads[0].update(price=9.99, isExpired=True)
        recheck(site, store, poster, cfg, wall)  # told
        n = len(tg.sent)
        store.close()
        restarted = Store(tmp_path / "state.db")
        restarted.make_rechecks_due()  # what a service start does
        recheck(site, restarted, poster, cfg, wall)
        assert notices(tg, n) == []
        restarted.close()

    def test_a_change_while_the_service_was_off_is_told(
        self, site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall,
        tmp_path: Path,
    ):
        cfg = config()
        post_threads(site, store, poster, cfg, 1)
        n = len(tg.sent)
        store.close()
        site.threads[0]["price"] = 9.99
        restarted = Store(tmp_path / "state.db")
        restarted.make_rechecks_due()
        recheck(site, restarted, poster, cfg, wall)
        assert notices(tg, n) == ["Ein Deal\n💶 19,99 € → 9,99 €"]
        restarted.close()

    def test_a_thread_without_a_recorded_price_only_records_it(
        self, site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall,
    ):
        cfg = config()
        post_threads(site, store, poster, cfg, 1)
        store._db.execute("UPDATE md_hearted SET notice_price = NULL")  # noqa: SLF001
        store._db.commit()  # noqa: SLF001  a state file from before Change notices
        n = len(tg.sent)
        site.threads[0]["price"] = 9.99
        recheck(site, store, poster, cfg, wall)
        assert notices(tg, n) == []
        wall.advance(HOUR)
        site.threads[0]["price"] = 5.0
        recheck(site, store, poster, cfg, wall)
        assert notices(tg, n) == ["Ein Deal\n💶 9,99 € → 5,00 €"]
