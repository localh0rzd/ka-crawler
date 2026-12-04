from __future__ import annotations

from tgpost import AdminWarner, TelegramError, backoff_delay
from tgpost.testing import FakeClock


class StubPoster:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[tuple[int | str, str]] = []

    def send_warning(self, chat_id: int | str, text: str) -> None:
        if self.fail:
            raise TelegramError("down")
        self.sent.append((chat_id, text))


def test_backoff_doubles_up_to_the_cap():
    assert [backoff_delay(n) for n in (1, 2, 3)] == [300, 600, 1200]
    assert backoff_delay(50) == 6 * 3600
    assert backoff_delay(2, base=120, cap=1000) == 240


def test_a_kind_is_warned_at_most_hourly_and_kinds_are_independent():
    clock, poster = FakeClock(), StubPoster()
    warner = AdminWarner(poster, 9, clock, {})  # type: ignore[arg-type]
    warner.warn("blocked", "a")
    warner.warn("blocked", "b")
    warner.warn("layout", "c")
    clock.sleep(3601)
    warner.warn("blocked", "d")
    assert [t for _, t in poster.sent] == ["a", "c", "d"]


def test_a_failed_send_does_not_silence_the_warning():
    clock, poster = FakeClock(), StubPoster(fail=True)
    warner = AdminWarner(poster, 9, clock, {})  # type: ignore[arg-type]
    warner.warn("blocked", "a")
    poster.fail = False
    warner.warn("blocked", "a")
    assert len(poster.sent) == 1


def test_a_dry_run_prints_instead_of_sending():
    out: list[str] = []
    poster = StubPoster()
    AdminWarner(poster, 9, FakeClock(), {}, dry_run=True, out=out.append).warn("k", "t")  # type: ignore[arg-type]
    assert out == ["WARNING: t"] and poster.sent == []
