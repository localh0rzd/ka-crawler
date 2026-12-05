"""The status message of "Post current matches" (ticket 10): what it says, how often it is
edited, which message wins, and that a failing edit never reaches the cycle."""

from __future__ import annotations


from tgpost import TelegramError
from tgpost.testing import FakeClock

from watcher.progress import EDIT_INTERVAL, SUPERSEDED, PostCurrentStatus, waiting_text
from watcher.source import PostCurrent, StatusMessage

CHAT = 42


class EditLog:
    """A `PostSender` of which only the edit is used: records the edits, can fail them."""

    def __init__(self) -> None:
        self.edits: list[tuple[int, str]] = []
        self.gone = False
        self.error: Exception | None = None

    def edit_message_text(self, chat_id: int | str, message_id: int, text: str) -> bool:
        if self.error is not None:
            raise self.error
        self.edits.append((message_id, text))
        return not self.gone

    def texts(self, message_id: int | None = None) -> list[str]:
        return [t for m, t in self.edits if message_id in (None, m)]


def status_with(request: int | None = 7) -> tuple[PostCurrentStatus, EditLog, FakeClock]:
    clock, log = FakeClock(), EditLog()
    status = PostCurrentStatus()
    status.bind(log, clock)  # type: ignore[arg-type]
    if request is not None:
        status.request("rad", StatusMessage(CHAT, request))
    return status, log, clock


def test_the_queued_text_and_the_request_identity():
    assert waiting_text("rad") == "⏳ 'rad': waiting for the next cycle…"
    # the same request, whatever message shows it
    assert PostCurrent("rad", StatusMessage(CHAT, 1)) == PostCurrent("rad")


def test_a_pass_is_shown_through_its_phases_to_done():
    status, log, clock = status_with()
    status.reading("rad", 1, 5)
    clock.sleep(EDIT_INTERVAL)
    status.reading("rad", 2, 5)
    status.checking("rad", 0, 52, 0)  # a new phase: at once
    clock.sleep(EDIT_INTERVAL)
    status.checking("rad", 14, 52, 3)
    status.finished("rad", 52, 5)
    assert log.texts() == [
        "⏳ 'rad': reading result pages (1/5)…",
        "⏳ 'rad': reading result pages (2/5)…",
        "⏳ 'rad': checking listings 0/52 · 0 posted",
        "⏳ 'rad': checking listings 14/52 · 3 posted",
        "✅ 'rad': done — 52 checked, 5 posted.",
    ]
    assert not status.pending("rad")  # done: nothing left to edit


def test_done_reads_clearly_with_nothing_posted_or_nothing_online():
    status, log, _ = status_with()
    status.finished("rad", 52, 0)
    assert log.texts() == ["✅ 'rad': done — 52 checked, none posted."]
    status, log, _ = status_with()
    status.finished("rad", 0, 0)
    assert log.texts() == ["✅ 'rad': done — nothing is online, nothing to post."]


def test_a_source_without_a_page_total_just_says_reading():
    status, log, _ = status_with()
    status.reading("rad")
    assert log.texts() == ["⏳ 'rad': reading result pages…"]


def test_edits_are_throttled_but_phase_changes_and_the_end_are_not():
    status, log, clock = status_with()
    status.checking("rad", 1, 50, 0)  # the first edit of a phase: at once
    for done in range(2, 10):  # 0.3 s apart: far below the interval
        clock.sleep(0.3)
        status.checking("rad", done, 50, 0)
    assert len(log.edits) == 1
    clock.sleep(EDIT_INTERVAL)
    status.checking("rad", 10, 50, 1)
    assert len(log.edits) == 2 and log.edits[-1][1].endswith("10/50 · 1 posted")
    status.reading("rad", 2, 5)  # a phase change goes through at once
    status.interrupted("rad", 10, 50, 1, "blocked")  # and so does an interruption
    status.finished("rad", 50, 1)  # and the end
    assert len(log.edits) == 5


def test_an_interrupted_pass_says_where_and_goes_on_in_the_same_message():
    status, log, clock = status_with()
    status.checking("rad", 14, 52, 3)
    status.interrupted("rad", 14, 52, 3, "blocked: HTTP 429")
    assert log.texts()[-1] == ("⚠️ 'rad': interrupted after 14/52 · 3 posted (blocked: HTTP 429); "
                               "it continues at the next cycle.")
    assert status.pending("rad")  # the request is still pending
    status.reading("rad", 1, 5)  # the next cycle: edited at once, the same message
    assert log.texts()[-1] == "⏳ 'rad': reading result pages (1/5)…"
    assert {m for m, _ in log.edits} == {7}
    status.interrupted("rad", 0, None, 0, None)
    assert log.texts()[-1] == ("⚠️ 'rad': interrupted while reading the result pages; "
                               "it continues at the next cycle.")


def test_the_newest_message_wins_and_the_old_one_says_so():
    status, log, _ = status_with(7)
    status.request("rad", StatusMessage(CHAT, 8))
    assert log.edits == [(7, SUPERSEDED)]
    status.reading("rad", 1, 5)
    assert log.edits[-1] == (8, "⏳ 'rad': reading result pages (1/5)…")
    status.request("rad", StatusMessage(CHAT, 8))  # the same message again: nothing to say
    status.request("rad", None)  # a request without a message keeps the one there is
    assert len(log.edits) == 2 and status.pending("rad")


def test_a_rename_moves_the_message_and_a_removal_drops_it():
    status, log, _ = status_with()
    status.move("rad", "gravel")
    status.reading("rad", 1, 5)  # nothing under the old name any more
    assert log.edits == []
    status.reading("gravel", 1, 5)
    assert log.edits == [(7, "⏳ 'gravel': reading result pages (1/5)…")]
    status.move("gravel", None)
    status.reading("gravel", 2, 5)
    assert len(log.edits) == 1 and not status.pending("gravel")


def test_a_failing_edit_never_reaches_the_cycle():
    status, log, clock = status_with()
    log.error = TelegramError("Bad Request: boom", 400)
    status.reading("rad", 1, 5)
    status.checking("rad", 1, 5, 0)
    status.finished("rad", 5, 0)  # no exception
    assert log.edits == []


def test_a_message_that_is_gone_is_not_edited_again():
    status, log, clock = status_with()
    log.gone = True
    status.reading("rad", 1, 5)
    clock.sleep(EDIT_INTERVAL)
    status.reading("rad", 2, 5)
    assert len(log.edits) == 1 and not status.pending("rad")


def test_nothing_is_edited_without_a_message_or_before_a_session_binds_telegram():
    status, log, _ = status_with(request=None)
    status.reading("rad", 1, 5)
    assert log.edits == []
    unbound = PostCurrentStatus()
    unbound.request("rad", StatusMessage(CHAT, 7))
    unbound.reading("rad", 1, 5)  # no exception
    assert unbound.pending("rad")


