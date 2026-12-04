"""Is a list page the real thing? Status code and page in, ok / blocked / layout change out."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .models import Thread
from .parser import parse_threads

BLOCK_STATUSES = frozenset({403, 429})

# Text of bot-protection interstitials. The reCAPTCHA sitekey that every normal mydealz page
# carries must not match: do not add a bare "captcha" here.
_CHALLENGE_MARKERS = (
    "just a moment...", "challenge-platform", "_cf_chl_opt", "verify you are human",
    "captcha-delivery.com", "datadome", "access denied", "attention required",
    "are you a human", "bist du ein mensch",
)


class Verdict(StrEnum):
    OK = "ok"
    BLOCKED = "blocked"
    LAYOUT = "layout"  # loads fine, but no Thread could be read


@dataclass(frozen=True)
class PageCheck:
    verdict: Verdict
    threads: tuple[Thread, ...] = ()
    reason: str = ""


def classify(status: int, html: str) -> PageCheck:
    """Judge a fetched list page. A page that yields Threads is ok whatever else it says; one
    without is a block when it looks like a challenge, else a layout change."""
    if status in BLOCK_STATUSES:
        return PageCheck(Verdict.BLOCKED, reason=f"HTTP {status}")
    threads = tuple(parse_threads(html))
    if threads:
        return PageCheck(Verdict.OK, threads)
    low = html.lower()
    if any(marker in low for marker in _CHALLENGE_MARKERS):
        return PageCheck(Verdict.BLOCKED, reason="challenge page")
    return PageCheck(Verdict.LAYOUT, reason="page without Threads")
