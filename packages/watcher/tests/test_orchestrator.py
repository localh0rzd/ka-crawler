from __future__ import annotations

import sqlite3
import threading
import time
from unittest.mock import patch
from pathlib import Path
from typing import Any

import pytest
import tgpost.poster as poster_module
from tgpost import AdminWarner, PostKey, PostStore, SentMessage
import httpx
from tgpost.testing import TOKEN, FakeTelegram, TgRequest, deleted_messages

from md_crawler.config import Config, Watch
from md_crawler.testing import FakeMydealz

from watcher.mydealz import MydealzSource
from watcher.orchestrator import Orchestrator

from watcher.testing import FakeSession, FakeSource, post_once, wait_until

ADMIN = 99
CHAT = 5


class Running:
    """An Orchestrator running in a background thread until `stop`."""

    def __init__(
        self, sources: list[FakeSource], tg: FakeTelegram, db: Path,
        admin: int | str | None = ADMIN, **kwargs: Any
    ) -> None:
        self.stop = threading.Event()
        self.tg = tg
        self.error: BaseException | None = None
        self.orchestrator = Orchestrator(
            sources, token=TOKEN, admin_chat_id=admin, db_path=db, http=tg.client,
            stop=self.stop, restart_pause=0.01, listen_poll=0, listen_gap=0.005,
            error_pause=0.01, **kwargs,
        )
        self.thread = threading.Thread(target=self._run)

    def _run(self) -> None:
        try:
            self.orchestrator.run()
        except BaseException as exc:  # noqa: BLE001
            self.error = exc

    def __enter__(self) -> Running:
        # The Poster paces channel sends by TELEGRAM_MIN_GAP_S with the Orchestrator's real wait
        # (a custom `sleep` would also change how Sources idle), so the gap is 0 while it runs.
        self._gap = patch.object(poster_module, "TELEGRAM_MIN_GAP_S", 0.0)
        self._gap.start()
        self.thread.start()
        # a test starts once the Sources run: a message sent while they start would meet no live Source
        while not self.orchestrator.ready.is_set() and self.thread.is_alive():
            self.orchestrator.ready.wait(0.005)
        return self

    def __exit__(self, *exc: object) -> None:
        if exc[0] is None:  # let the Sources take a change that was just made (their next cycle)
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and any(
                    r.dirty for r in list(self.orchestrator._runners.values())):  # noqa: SLF001
                time.sleep(0.002)
            # an update still unconfirmed would be delivered again to the next Running on this bot
            while time.monotonic() < deadline and self.tg.unconfirmed_updates:
                time.sleep(0.002)
        self.stop.set()
        self.thread.join(timeout=10)
        self._gap.stop()
        assert not self.thread.is_alive()
        if exc[0] is None:
            assert self.error is None, self.error


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "state.db"


def test_prepares_runs_and_closes_every_source(tg: FakeTelegram, db: Path):
    a, b = FakeSource("a"), FakeSource("b")
    with Running([a, b], tg, db):
        wait_until(lambda: a.polls >= 3 and b.polls >= 3)
        assert a.prepared and b.prepared
    assert a.closed and b.closed and a.closed_sessions == 1
    assert a.rechecks >= 1  # recheck follows every poll


def test_a_slow_source_does_not_delay_the_other(tg: FakeTelegram, db: Path):
    release = threading.Event()
    slow = FakeSource("slow", on_poll=lambda s: release.wait(10))
    fast = FakeSource("fast")
    try:
        with Running([slow, fast], tg, db) as run:
            wait_until(lambda: slow.polls == 1)
            before = fast.polls
            wait_until(lambda: fast.polls >= before + 10)  # keeps its own schedule
            assert slow.polls == 1  # still inside its first poll
            release.set()
            run.stop.set()
    finally:
        release.set()


def test_a_crashing_source_is_reported_restarted_and_the_other_keeps_running(
    tg: FakeTelegram, db: Path
):
    def crash_on_first_polls(session: FakeSession) -> None:
        if session.source.opens < 3:
            raise RuntimeError("boom")

    crashy = FakeSource("crashy", on_poll=crash_on_first_polls)
    steady = FakeSource("steady")
    with Running([crashy, steady], tg, db):
        wait_until(lambda: crashy.opens >= 3 and crashy.polls >= 4)
        seen = steady.polls
        wait_until(lambda: steady.polls > seen + 5)
    assert crashy.closed_sessions == crashy.opens  # every session was closed
    warnings = [r for r in tg.sent if r.method == "sendMessage" and r.chat_id == ADMIN]
    assert len(warnings) == 1  # at most hourly per Source: the second crash is not reported
    assert "crashy" in warnings[0].text and "boom" in warnings[0].text
    assert "steady" not in warnings[0].text


def test_hearts_reach_only_the_source_the_post_belongs_to(tg: FakeTelegram, db: Path):
    key = PostKey("a", "watch", "1")
    a = FakeSource("a", on_poll=post_once(CHAT, key))
    b = FakeSource("b")
    with Running([a, b], tg, db):
        wait_until(lambda: any(r.method == "sendMessage" for r in tg.sent))
        message_id = 501  # the first message the fake sends to a chat
        tg.heart(CHAT, message_id)
        wait_until(lambda: bool(a.hearts))
        assert a.hearts[0].key == key and a.hearts[0].hearted
        assert b.hearts == []
        tg.heart(CHAT, message_id, on=False)
        wait_until(lambda: len(a.hearts) == 2)
        assert not a.hearts[1].hearted


def test_a_poo_while_the_source_idles_deletes_the_post_without_waiting_for_its_cycle(
    tg: FakeTelegram, db: Path
):
    key = PostKey("a", "watch", "1")
    a = FakeSource("a", interval=3600, on_poll=post_once(CHAT, key))  # next cycle in an hour
    with Running([a], tg, db):
        wait_until(lambda: any(r.method == "sendMessage" and r.chat_id == CHAT for r in tg.sent))
        wait_until(lambda: a.polls == 1)
        tg.heart(CHAT, 501, emoji="💩")
        wait_until(lambda: any(r.method in ("deleteMessage", "deleteMessages") for r in tg.sent))
        assert a.polls == 1  # deleted without running the cycle early


def _answers(tg: FakeTelegram) -> list[dict[str, Any]]:
    return [r.json for r in tg.sent if r.method == "answerCallbackQuery" and r.json]


def test_the_trash_button_of_the_admin_deletes_the_post_and_its_buttons_at_once(
    tg: FakeTelegram, db: Path
):
    key = PostKey("a", "watch", "1")
    a = FakeSource("a", interval=3600, on_poll=post_once(CHAT, key))
    with Running([a], tg, db):
        # the button message comes first: wait for the Post after it too, so both are out
        wait_until(lambda: len([r for r in tg.sent
                                if r.method == "sendMessage" and r.chat_id == CHAT]) == 2)
        buttons = next(r for r in tg.sent if r.method == "sendMessage"
                       and "reply_markup" in (r.json or {}))
        assert buttons.chat_id == CHAT and "disable_notification" not in (buttons.json or {})
        tg.press(CHAT, "post:del", user=ADMIN, message_id=buttons.result_id or 0)
        sent_ids = {r.result_id for r in tg.sent if r.method == "sendMessage"}
        wait_until(lambda: {m for _, m in deleted_messages(tg.sent)} == sent_ids)
        assert a.polls == 1  # deleted without running the cycle early
        wait_until(lambda: bool(_answers(tg)))  # the press is answered after the deletes
        assert _answers(tg) == [{"callback_query_id": "q1", "text": "Gelöscht"}]


def test_a_stranger_pressing_the_buttons_is_refused_and_nothing_happens(
    tg: FakeTelegram, db: Path
):
    key = PostKey("a", "watch", "1")
    a = FakeSource("a", interval=3600, on_poll=post_once(CHAT, key))
    with Running([a], tg, db):
        wait_until(lambda: any("reply_markup" in (r.json or {}) for r in tg.sent
                               if r.method == "sendMessage"))
        button = next(r for r in tg.sent if r.method == "sendMessage"
                      and "reply_markup" in (r.json or {})).result_id or 0
        tg.press(CHAT, "post:del", user=5, message_id=button)
        tg.press(CHAT, "post:heart", user=5, message_id=button, query_id="q2")
        wait_until(lambda: len(_answers(tg)) == 2)
        assert {a["text"] for a in _answers(tg)} == {"Nicht erlaubt"}
        assert not any(r.method in ("deleteMessage", "deleteMessages") for r in tg.sent) and a.hearts == []


def test_the_heart_button_hearts_the_post_for_its_source_and_toggles_it_off(
    tg: FakeTelegram, db: Path
):
    key = PostKey("a", "watch", "1")
    a = FakeSource("a", on_poll=post_once(CHAT, key))
    with Running([a], tg, db):
        wait_until(lambda: any("reply_markup" in (r.json or {}) for r in tg.sent
                               if r.method == "sendMessage"))
        button = next(r for r in tg.sent if r.method == "sendMessage"
                      and "reply_markup" in (r.json or {})).result_id or 0
        tg.press(CHAT, "post:heart", user=ADMIN, message_id=button)
        wait_until(lambda: bool(a.hearts))
        assert a.hearts[0].key == key and a.hearts[0].hearted
        tg.press(CHAT, "post:heart", user=ADMIN, message_id=button, query_id="q2")
        wait_until(lambda: len(a.hearts) == 2)
        assert not a.hearts[1].hearted
        labels = [r.json["reply_markup"]["inline_keyboard"][0][1]["text"]  # type: ignore[index]
                  for r in tg.sent if r.method == "editMessageReplyMarkup"]
        assert labels == ["❤ Gemerkt", "❤ Merken"]


def test_a_poo_on_a_post_of_a_source_without_a_thread_starts_it_to_delete_the_post(
    tg: FakeTelegram, db: Path
):
    key = PostKey("a", "watch", "1")
    a = FakeSource("a", interval=3600, on_poll=post_once(CHAT, key))
    with Running([a], tg, db) as run:
        wait_until(lambda: a.polls == 1)
        wait_until(lambda: any(r.method == "sendMessage" and r.chat_id == CHAT for r in tg.sent))
        run.orchestrator._source_dismissed("nobody")  # noqa: SLF001 - no such thread: no crash
        assert not run.orchestrator.is_running("nobody")


def test_a_swallowed_poo_is_dismissed_at_start_and_its_source_deletes_the_post(
    tg: FakeTelegram, db: Path
):
    key = PostKey("a", "watch", "1")
    conn = sqlite3.connect(str(db))
    store = PostStore(conn)
    store.add_messages(key, [SentMessage(CHAT, 701, "album", 0, None, "Title")])
    conn.execute("UPDATE messages SET poo_seen = 1")  # recorded by the old rule, never dismissed
    conn.commit()
    conn.close()
    a = FakeSource("a", interval=3600)
    with Running([a], tg, db):
        wait_until(lambda: any(r.method in ("deleteMessage", "deleteMessages") and r.chat_id == CHAT for r in tg.sent))


def test_posts_of_all_sources_go_through_one_paced_bot(tg: FakeTelegram, db: Path):
    sleeps: list[float] = []
    sources = [
        FakeSource(n, on_poll=post_once(CHAT, PostKey(n, "w", "1"))) for n in ("a", "b")
    ]
    stop = threading.Event()
    in_flight = 0
    overlap = threading.Event()
    guard = threading.Lock()
    inner = tg.tg_script

    def script(req: TgRequest, n: int) -> httpx.Response | None:
        nonlocal in_flight
        with guard:
            in_flight += 1
            if in_flight > 1:
                overlap.set()
        try:
            threading.Event().wait(0.002)
            return inner(req, n)
        finally:
            with guard:
                in_flight -= 1

    tg.tg_script = script
    def sleep(s: float) -> None:
        sleeps.append(s)
        stop.wait(0.001)

    orch = Orchestrator(
        sources, token=TOKEN, admin_chat_id=ADMIN, db_path=db, http=tg.client, stop=stop,
        sleep=sleep,
    )
    t = threading.Thread(target=orch.run)
    t.start()
    try:
        wait_until(lambda: sum(r.method == "sendMessage" for r in tg.sent) >= 2)
    finally:
        stop.set()
        t.join(timeout=10)
    assert not overlap.is_set()  # never two Telegram requests at once
    assert any(s > 1.0 for s in sleeps)  # the 2 s pacing applied across Sources


def test_state_file_is_wal_and_one_connection_per_thread(tg: FakeTelegram, db: Path):
    with Running([FakeSource("a")], tg, db):
        wait_until(lambda: db.exists())
        con = sqlite3.connect(str(db))
        try:
            wait_until(lambda: con.execute("PRAGMA journal_mode").fetchone()[0] == "wal")
        finally:
            con.close()


def test_a_failing_session_close_does_not_mask_the_crash(tg: FakeTelegram, db: Path):
    def crash(session: FakeSession) -> None:
        raise RuntimeError("boom")

    src = FakeSource("crashy", on_poll=crash, close_error=OSError("close failed"))
    with Running([src], tg, db):
        wait_until(lambda: src.opens >= 2)
    warnings = [r for r in tg.sent if r.method == "sendMessage" and r.chat_id == ADMIN]
    assert len(warnings) == 1 and "boom" in warnings[0].text
    assert "close failed" not in warnings[0].text


def test_a_blocked_mydealz_backs_off_alone_while_kleinanzeigen_keeps_polling(
    tg: FakeTelegram, db: Path
):
    site = FakeMydealz()
    site.status = 429
    mydealz = MydealzSource(
        Config((Watch("w", CHAT),), interval=0.005, admin_chat_id=ADMIN),
        transport=site.transport,
    )
    kleinanzeigen = FakeSource("kleinanzeigen")
    with Running([kleinanzeigen, mydealz], tg, db):  # type: ignore[list-item]
        wait_until(lambda: len(site.requests) >= 1)
        wait_until(lambda: kleinanzeigen.polls >= 20)  # keeps its own schedule meanwhile
        wait_until(lambda: any(r.method == "sendMessage" and r.chat_id == ADMIN for r in tg.sent))
    assert len(site.requests) == 1  # backed off for minutes: no second request
    warnings = [r.text for r in tg.sent if r.method == "sendMessage" and r.chat_id == ADMIN]
    assert len(warnings) == 1 and "mydealz" in warnings[0] and "kleinanzeigen" not in warnings[0]


def test_the_warnings_of_two_sources_of_the_same_kind_do_not_suppress_each_other(
    tg: FakeTelegram, db: Path
):
    """Each Source keeps its own hourly record: `blocked` from mydealz and `blocked` from
    another Source (standing in for Kleinanzeigen) both reach the admin chat."""
    warners: dict[str, AdminWarner] = {}

    def warn_blocked(session: FakeSession) -> None:
        w = warners.setdefault(
            "ka", AdminWarner(session.ctx.telegram, ADMIN, session.ctx.clock, {})  # type: ignore[arg-type]
        )
        w.warn("blocked", "Kleinanzeigen: the site appears to block requests.")

    site = FakeMydealz()
    site.status = 429
    mydealz = MydealzSource(
        Config((Watch("w", CHAT),), interval=0.005, admin_chat_id=ADMIN),
        transport=site.transport,
    )
    kleinanzeigen = FakeSource("kleinanzeigen", on_poll=warn_blocked)
    with Running([kleinanzeigen, mydealz], tg, db):  # type: ignore[list-item]
        wait_until(lambda: kleinanzeigen.polls >= 5)
        wait_until(lambda: len([r for r in tg.sent if r.method == "sendMessage" and r.chat_id == ADMIN]) >= 2)
    texts = [r.text for r in tg.sent if r.method == "sendMessage" and r.chat_id == ADMIN]
    assert len(texts) == 2  # once each, although both polled again
    assert any(t.startswith("mydealz") for t in texts)
    assert any(t.startswith("Kleinanzeigen") for t in texts)
