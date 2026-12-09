"""The hub's lock: the Admin chat is not held up by what the Sources do, and goes first."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable

import httpx
from tgpost import Post, PostKey, PostStore
from tgpost.testing import TOKEN, FakeClock, FakeTelegram, TgRequest

from watcher.hub import TelegramHub

CHAT = 5
ADMIN = 99
WAIT = 5.0


class LockedClock(FakeClock):
    """A fake clock several threads may advance."""

    def __init__(self) -> None:
        super().__init__()
        self._guard = threading.Lock()

    def sleep(self, seconds: float) -> None:
        with self._guard:
            super().sleep(seconds)


def make_hub(
    tg: FakeTelegram, clock: FakeClock, sleep: Callable[[float], None] | None = None,
    sources: tuple[str, ...] = ("a", "b"),
) -> TelegramHub:
    db = sqlite3.connect(":memory:", check_same_thread=False)
    hub = TelegramHub(tg.client, TOKEN, sleep or clock.sleep, clock, PostStore(db), sources)
    for name in sources:
        hub.set_download(name, tg.download)
    return hub


def post(photos: tuple[str, ...] = ()) -> Post:
    return Post(photos, "title", "body", "https://example.test/x")


def run(target: Callable[[], object]) -> threading.Thread:
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread


def test_an_admin_send_is_not_blocked_by_a_sources_pacing_sleep() -> None:
    tg, clock = FakeTelegram(), LockedClock()
    in_sleep, release = threading.Event(), threading.Event()

    def sleep(seconds: float) -> None:
        in_sleep.set()
        assert release.wait(WAIT)
        clock.sleep(seconds)

    hub = make_hub(tg, clock, sleep)
    view = hub.view("a")
    view.send_post(CHAT, PostKey("a", "w", "1"), post())  # the next send has to wait 2 s
    source = run(lambda: view.send_post(CHAT, PostKey("a", "w", "2"), post()))
    assert in_sleep.wait(WAIT)
    try:
        started = time.monotonic()
        hub.send_message(ADMIN, "hello")  # would wait for `release` if the sleep held the lock
        assert time.monotonic() - started < 2
    finally:
        release.set()
        source.join(WAIT)
    assert [r.method for r in tg.sent][-3:] == ["sendMessage"] * 3  # post 1, the admin, post 2
    assert not source.is_alive()


def test_an_admin_send_is_not_blocked_by_a_sources_photo_download() -> None:
    tg, clock = FakeTelegram(), LockedClock()
    downloading, release = threading.Event(), threading.Event()
    hub = make_hub(tg, clock)

    def slow_download(url: str) -> bytes:
        downloading.set()
        assert release.wait(WAIT)
        return tg.download(url)

    hub.set_download("a", slow_download)
    source = run(lambda: hub.view("a").send_post(
        CHAT, PostKey("a", "w", "1"), post(("https://img.test/1.jpg",))))
    assert downloading.wait(WAIT)
    try:
        hub.send_message(ADMIN, "hello")
    finally:
        release.set()
        source.join(WAIT)
    assert [r.method for r in tg.sent] == ["sendMessage", "sendMediaGroup", "sendMessage"]  # admin first, then the post
    assert not source.is_alive()


def test_a_failed_photo_download_is_skipped_not_fatal() -> None:
    tg, clock = FakeTelegram(), LockedClock()
    tg.photo_failures.add("https://img.test/bad.jpg")
    hub = make_hub(tg, clock)
    hub.view("a").send_post(
        CHAT, PostKey("a", "w", "1"), post(("https://img.test/bad.jpg", "https://img.test/ok.jpg")))
    (album,) = [r for r in tg.sent if r.method == "sendMediaGroup"]
    assert len(album.media) == 1


def test_the_gap_between_channel_posts_holds_across_sources() -> None:
    tg, clock = FakeTelegram(), LockedClock()
    times: list[float] = []
    inner = tg.tg_script

    def script(req: TgRequest, n: int) -> httpx.Response | None:
        times.append(clock.now)  # called with the lock held, one request at a time
        return inner(req, n)

    tg.tg_script = script
    hub = make_hub(tg, clock)

    def send(name: str) -> None:
        for i in range(4):
            hub.view(name).send_post(CHAT, PostKey(name, "w", str(i)), post())

    threads = [run(lambda n=n: send(n)) for n in ("a", "b")]
    for t in threads:
        t.join(WAIT * 4)
    assert len(times) == 8
    assert all(later - earlier >= 2.0 for earlier, later in zip(times, times[1:], strict=False))


def test_an_admin_waiter_goes_before_a_source_that_asks_again() -> None:
    hub = make_hub(FakeTelegram(), LockedClock())
    order: list[str] = []
    holding, let_go = threading.Event(), threading.Event()

    def holder() -> None:
        with hub._exclusive("a"):
            holding.set()
            assert let_go.wait(WAIT)

    def source() -> None:
        with hub._exclusive("b"):
            order.append("source")

    def admin() -> None:
        with hub._exclusive():
            order.append("admin")

    first = run(holder)
    assert holding.wait(WAIT)
    waiting_source = run(source)  # asks first
    time.sleep(0.05)
    waiting_admin = run(admin)  # asks later
    deadline = time.monotonic() + WAIT
    while hub._admin_waiting < 1 and time.monotonic() < deadline:
        time.sleep(0.005)
    let_go.set()
    for t in (first, waiting_source, waiting_admin):
        t.join(WAIT)
    assert order == ["admin", "source"]


def test_a_source_looping_on_the_lock_cannot_starve_the_admin() -> None:
    hub = make_hub(FakeTelegram(), LockedClock())
    stop = threading.Event()
    counted = []

    def looping_source() -> None:
        while not stop.is_set():
            with hub._exclusive("a"):
                counted.append(1)
                time.sleep(0.001)

    sources = [run(looping_source) for _ in range(3)]
    time.sleep(0.05)
    started = time.monotonic()
    for _ in range(5):
        with hub._exclusive():
            pass
    elapsed = time.monotonic() - started
    stop.set()
    for t in sources:
        t.join(WAIT)
    assert elapsed < 1.0
    assert counted


def test_two_sources_posts_never_interleave() -> None:
    tg, clock = FakeTelegram(), LockedClock()
    downloading, release = threading.Event(), threading.Event()
    hub = make_hub(tg, clock)

    def slow_download(url: str) -> bytes:
        downloading.set()
        assert release.wait(WAIT)
        return tg.download(url)

    hub.set_download("a", slow_download)
    first = run(lambda: hub.view("a").send_post(
        CHAT, PostKey("a", "w", "1"), post(("https://img.test/1.jpg",))))
    assert downloading.wait(WAIT)
    second = run(lambda: hub.view("b").send_post(CHAT, PostKey("b", "w", "1"), post()))
    time.sleep(0.1)
    hub.send_message(ADMIN, "hello")  # the Admin chat may use the gap
    assert [r.method for r in tg.sent] == ["sendMessage"]  # source b waits for a's whole Post
    release.set()
    first.join(WAIT)
    second.join(WAIT)
    texts = [r.json["text"] if r.json else r.method for r in tg.sent]
    assert texts[0] == "hello"
    assert [r.method for r in tg.sent[1:]] == ["sendMediaGroup", "sendMessage", "sendMessage"]


def test_a_poo_dismisses_a_post_and_only_its_sources_turn_deletes_it() -> None:
    tg, clock = FakeTelegram(), FakeClock()
    hub = make_hub(tg, clock)
    key = PostKey("a", "w", "1")
    hub.view("a").send_post(CHAT, key, post())
    rows = len(hub._poster.store.messages(key))  # noqa: SLF001
    first = hub._poster.store.messages(key)[0]  # noqa: SLF001
    tg.heart(CHAT, first.message_id, emoji="💩", user=5)
    hub.poll_updates(0)
    assert hub._poster.store.pending_dismissals("a") == [key]  # noqa: SLF001
    sent = len(tg.sent)
    hub.end_dismissed("b")  # another Source's turn deletes nothing of it
    assert len(tg.sent) == sent
    hub.end_dismissed("a")
    assert [r.method for r in tg.sent[sent:]] == ["deleteMessage"] * rows
    assert hub._poster.store.pending_dismissals("a") == []  # noqa: SLF001
    hub.end_dismissed("a")
    assert len(tg.sent) == sent + rows


def test_a_poo_tells_the_owning_source_at_once() -> None:
    tg, clock = FakeTelegram(), FakeClock()
    told: list[str] = []
    db = sqlite3.connect(":memory:", check_same_thread=False)
    hub = TelegramHub(tg.client, TOKEN, clock.sleep, clock, PostStore(db), ("a", "b"),
                      on_dismissed=told.append)
    hub.set_download("a", tg.download)
    key = PostKey("a", "w", "1")
    hub.view("a").send_post(CHAT, key, post())
    first = hub._poster.store.messages(key)[0]  # noqa: SLF001
    tg.heart(CHAT, first.message_id, emoji="💩", user=5)
    hub.poll_updates(0)
    assert told == ["a"]


def test_ending_dismissed_posts_takes_the_lock_once_per_post() -> None:
    tg, clock = FakeTelegram(), FakeClock()
    hub = make_hub(tg, clock)
    keys = [PostKey("a", "w", str(n)) for n in (1, 2, 3)]
    for key in keys:
        hub.view("a").send_post(CHAT, key, post())
        first = hub._poster.store.messages(key)[0]  # noqa: SLF001
        tg.heart(CHAT, first.message_id, emoji="💩", user=5)
    hub.poll_updates(0)
    held: list[bool] = []
    original = hub._poster.delete_post  # noqa: SLF001

    def spy(key: PostKey, stale_text: str) -> None:
        held.append(hub._held)  # noqa: SLF001
        original(key, stale_text)
        held.append(hub._held)  # noqa: SLF001

    hub._poster.delete_post = spy  # type: ignore[method-assign]  # noqa: SLF001
    acquired = 0
    acquire = hub._acquire  # noqa: SLF001

    def counting(source: str | None) -> None:
        nonlocal acquired
        acquired += 1
        acquire(source)

    hub._acquire = counting  # type: ignore[method-assign]  # noqa: SLF001
    hub.end_dismissed("a")
    assert hub._poster.store.pending_dismissals("a") == []  # noqa: SLF001
    assert acquired >= 1 + len(keys)  # one look at the pending list, one turn per Post
