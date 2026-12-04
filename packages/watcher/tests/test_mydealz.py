"""The mydealz Source as the Orchestrator drives it."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from md_crawler.config import Config, Watch
from md_crawler.testing import FakeMydealz, thread_json
from tgpost import Post, PostKey
from tgpost.testing import FakeClock

from watcher.mydealz import MydealzSource
from watcher.source import SourceContext


class RecordingTelegram:
    def __init__(self) -> None:
        self.posts: list[tuple[int | str, PostKey, Post]] = []

    def send_post(self, chat_id, key, post, on_progress=lambda p: None):  # type: ignore[no-untyped-def]
        self.posts.append((chat_id, key, post))


def make(tmp_path: Path, site: FakeMydealz, *, interval: float = 100.0):
    source = MydealzSource(Config((Watch("w", 5),), interval), transport=site.transport)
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
        before = clock()
        session.poll()
        delays.add(round(session.due_at() - before))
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
