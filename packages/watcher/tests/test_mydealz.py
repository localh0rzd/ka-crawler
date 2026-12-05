"""The mydealz Source as the Orchestrator drives it."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from md_crawler.config import Config, Watch
from md_crawler.testing import FakeMydealz, thread_json
from md_crawler.cycle import backoff_delay
from md_crawler.store import Store
from tgpost import Post, PostKey, SendProgress, SentMessage
from tgpost.testing import FakeClock

from watcher.mydealz import MydealzSource
from watcher.source import Heart, SourceContext


class RecordingTelegram:
    def __init__(self) -> None:
        self.posts: list[tuple[int | str, PostKey, Post]] = []
        self.warnings: list[tuple[int | str, str]] = []

    def send_warning(self, chat_id: int | str, text: str) -> None:
        self.warnings.append((chat_id, text))

    def send_post(self, chat_id, key, post, on_progress=lambda p: None):  # type: ignore[no-untyped-def]
        self.posts.append((chat_id, key, post))


def seed_post(db: Path, key: PostKey) -> None:
    """Put a sent Post of `key` into the Message map, as the Source's earlier run left it."""
    store = Store(db)
    store.posts.save_progress(key, SendProgress(True, 1, (), (SentMessage(5, 1, "header", 0),)))
    store.close()


def make(tmp_path: Path, site: FakeMydealz, *, interval: float = 100.0):
    source = MydealzSource(
        Config((Watch("w", 5),), interval, admin_chat_id=99), transport=site.transport
    )
    clock, tg = FakeClock(), RecordingTelegram()
    source.prepare(tmp_path / "s.db", clock.sleep)
    ctx = SourceContext(tmp_path / "s.db", tg, clock, clock.sleep, lambda: False)  # type: ignore[arg-type]
    return source, source.open(ctx), clock, tg


def test_a_session_polls_silently_first_then_posts_new_threads_keyed_by_source_and_watch(
    tmp_path: Path,
):
    site = FakeMydealz()
    site.threads = [thread_json(1)]
    source, session, clock, tg = make(tmp_path, site)
    session.poll()
    assert tg.posts == []
    site.threads = [thread_json(2), thread_json(1)]
    session.poll()
    [(chat, key, post)] = tg.posts
    assert chat == 5 and key == PostKey("mydealz", "w", "2")
    assert post.photos and post.caption.startswith("Ein Deal")
    session.close()
    source.close()


def test_the_next_poll_is_due_after_the_interval_with_twenty_percent_jitter(tmp_path: Path):
    site = FakeMydealz()
    site.threads = [thread_json(1)]
    source, session, clock, tg = make(tmp_path, site, interval=100.0)
    assert session.due_at() <= clock()  # due at once
    delays = set()
    for _ in range(30):
        session.poll()  # its polite pauses (the /hot read) move the clock; the delay counts after
        delays.add(round(session.due_at() - clock()))
    assert all(80 <= d <= 120 for d in delays) and len(delays) > 5
    session.close()
    source.close()


def test_photos_are_downloaded_through_the_source_client(tmp_path: Path):
    site = FakeMydealz()
    source, session, *_ = make(tmp_path, site)
    site_image = "https://www.mydealz.de/alles"  # any URL the fake site answers
    assert session.download(site_image).startswith(b"<html>")
    session.close()
    source.close()


def test_a_mydealz_poll_failure_does_not_raise(tmp_path: Path):
    site = FakeMydealz()
    site.status = 500
    source, session, clock, tg = make(tmp_path, site)
    session.poll()  # logged; retried next interval
    assert session.due_at() > clock()
    session.close()
    source.close()



def test_startup_logs_the_rules_of_every_watch(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    site = FakeMydealz()
    with caplog.at_level(logging.INFO, logger="watcher.mydealz"):
        source, session, *_ = make(tmp_path, site)
    assert "mydealz watch w: types=deal,voucher" in caplog.text
    session.close()
    source.close()


def test_a_block_pushes_the_next_poll_out_exponentially_and_warns_the_admin_once(tmp_path: Path):
    site = FakeMydealz()
    site.status = 429
    source, session, clock, tg = make(tmp_path, site, interval=100.0)
    session.poll()
    assert session.due_at() - clock() == backoff_delay(1)
    session.poll()
    assert session.due_at() - clock() == backoff_delay(2)
    [(chat, text)] = tg.warnings
    assert chat == 99 and "mydealz" in text
    site.status, site.threads = 200, [thread_json(1)]
    session.poll()  # back to normal: the interval again
    assert session.due_at() - clock() <= 120
    session.close()
    source.close()


def test_the_backoff_survives_a_restart_of_the_session(tmp_path: Path):
    site = FakeMydealz()
    site.status = 429
    source, session, clock, tg = make(tmp_path, site)
    session.poll()
    session.close()
    session2 = source.open(SourceContext(tmp_path / "s.db", tg, clock, clock.sleep, lambda: False))  # type: ignore[arg-type]
    assert session2.due_at() - clock() == backoff_delay(1)
    session2.poll()
    assert session2.due_at() - clock() == backoff_delay(2)
    session2.close()
    source.close()


class EditingTelegram(RecordingTelegram):
    def __init__(self) -> None:
        super().__init__()
        self.edits: list[tuple[int | str, PostKey, Post]] = []

    def update_post(self, key, chat_id, post, surplus_text=""):  # type: ignore[no-untyped-def]
        self.edits.append((chat_id, key, post))


def test_a_hearted_thread_is_rechecked_by_the_session_and_an_unhearted_one_is_not(
    tmp_path: Path,
):
    site = FakeMydealz()
    site.threads = [thread_json(1, title="Alt")]
    source = MydealzSource(
        Config((Watch("w", 5),), 100.0, admin_chat_id=99), transport=site.transport
    )
    clock, tg = FakeClock(), EditingTelegram()
    source.prepare(tmp_path / "s.db", clock.sleep)
    ctx = SourceContext(tmp_path / "s.db", tg, clock, clock.sleep, lambda: False)  # type: ignore[arg-type]
    seed_post(tmp_path / "s.db", PostKey("mydealz", "w", "1"))
    session = source.open(ctx)
    key = PostKey("mydealz", "w", "1")
    session.recheck()
    assert tg.edits == []  # nothing is hearted
    session.apply_hearts([Heart(key, True)])
    site.threads = [thread_json(1, title="Neu")]
    session.recheck()
    [(chat, edited, post)] = tg.edits
    assert chat == 5 and edited == key and post.caption.startswith("Neu")
    session.apply_hearts([Heart(key, False)])
    tg.edits.clear()
    clock.sleep(7200)
    session.recheck()
    assert tg.edits == []
    session.close()
    source.close()


def test_prepare_makes_a_recently_checked_hearted_thread_due_again(tmp_path: Path):
    db = tmp_path / "s.db"
    store = Store(db)
    store.on_hearted(PostKey("mydealz", "w", "1"), True)
    store.mark_checked("1", 1_000.0)
    assert store.due_rechecks(1_010.0, 3600.0, 10) == []
    store.close()
    site = FakeMydealz()
    source = MydealzSource(
        Config((Watch("w", 5),), 100.0, admin_chat_id=99), transport=site.transport
    )
    source.prepare(db, FakeClock().sleep)
    store = Store(db)
    assert store.due_rechecks(1_010.0, 3600.0, 10) == [("1", None)]
    store.close()
    source.close()


def test_no_recheck_runs_right_after_a_blocked_poll(tmp_path: Path):
    site = FakeMydealz()
    site.threads = [thread_json(1)]
    source = MydealzSource(
        Config((Watch("w", 5),), 100.0, admin_chat_id=99), transport=site.transport
    )
    clock, tg = FakeClock(), EditingTelegram()
    source.prepare(tmp_path / "s.db", clock.sleep)
    ctx = SourceContext(tmp_path / "s.db", tg, clock, clock.sleep, lambda: False)  # type: ignore[arg-type]
    seed_post(tmp_path / "s.db", PostKey("mydealz", "w", "1"))
    session = source.open(ctx)
    session.apply_hearts([Heart(PostKey("mydealz", "w", "1"), True)])
    site.status = 429
    session.poll()
    site.requests.clear()
    session.recheck()
    assert site.requests == [] and tg.edits == []  # the site was not hit again
    site.status = 200
    session.poll()
    session.recheck()  # an ordinary cycle re-checks again
    assert len(site.thread_requests) == 1
    session.close()
    source.close()
