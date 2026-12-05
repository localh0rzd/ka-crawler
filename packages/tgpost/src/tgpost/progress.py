"""Where a "Post current matches" pass reports how far it is."""

from __future__ import annotations

from typing import Protocol


class PostCurrentProgress(Protocol):
    """What a Source's cycle tells while it works through a "Post current matches" request for a
    Watch: reading the result pages, judging the listings one by one, and how it ended. The
    crawlers know nothing of who listens; the Orchestrator's side turns this into a status
    message. Calls come in the Source's thread and must not raise."""

    def reading(self, watch: str, page: int | None = None, pages: int | None = None) -> None:
        """The result pages are being read: page `page` of at most `pages` (None: not known)."""
        ...

    def checking(self, watch: str, done: int, total: int, posted: int) -> None:
        """`done` of `total` listings are judged, `posted` of them sent as Posts."""
        ...

    def finished(self, watch: str, checked: int, posted: int) -> None:
        """Every listing is judged; the request is done."""
        ...

    def interrupted(
        self, watch: str, done: int, total: int | None, posted: int, reason: str | None
    ) -> None:
        """The pass stopped early (a block, a failed send, shutdown, an error) and stays pending.
        `total` is None while the result pages were still being read."""
        ...
