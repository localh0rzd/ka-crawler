"""Is a list page the real thing? Status code and page in, ok / blocked / layout change out.

This is the one place that decides; the client only hands over what the site answered."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .models import Thread
from .parser import ParseError, parse_description_links, parse_thread_page, parse_threads

BLOCK_STATUSES = frozenset({403, 429})
GONE_STATUS = 410

# Text of bot-protection interstitials. The reCAPTCHA sitekey that every normal mydealz page
# carries must not match: do not add a bare "captcha" here.
_CHALLENGE_MARKERS = (
    "just a moment...", "challenge-platform", "_cf_chl_opt", "verify you are human",
    "captcha-delivery.com", "datadome", "are you a human", "bist du ein mensch",
)
# Generic words that only count together with the name of a protection vendor: a broken
# mydealz page may say "Access denied" too, and that is a layout change, not a block.
_GENERIC_MARKERS = ("access denied", "attention required")
_VENDORS = ("cloudflare", "datadome")


class Verdict(StrEnum):
    OK = "ok"
    BLOCKED = "blocked"
    LAYOUT = "layout"  # loads fine, but no Thread could be read
    ERROR = "error"  # an HTTP error status that is no block (e.g. a plain 500)
    GONE = "gone"  # a Thread page answering 410: the Thread was deleted


@dataclass(frozen=True)
class PageCheck:
    verdict: Verdict
    threads: tuple[Thread, ...] = ()
    reason: str = ""
    description: str = ""  # of a Thread page
    links: tuple[str, ...] = ()  # link targets standing in `description` for ellipsized link texts
    thread: Thread | None = None  # the fresh Thread of a Thread page


def _looks_like_challenge(low: str) -> bool:
    if any(marker in low for marker in _CHALLENGE_MARKERS):
        return True
    return any(m in low for m in _GENERIC_MARKERS) and any(v in low for v in _VENDORS)


def classify(status: int, html: str) -> PageCheck:
    """Judge a fetched list page. HTTP 403/429 and challenge pages (with any status, Cloudflare
    uses 403 and 503) are blocks. A 200 page that yields Threads is ok whatever else it says;
    one without is a layout change. Any other error status is just an error."""
    if status in BLOCK_STATUSES:
        return PageCheck(Verdict.BLOCKED, reason=f"HTTP {status}")
    threads = tuple(parse_threads(html)) if status == 200 else ()
    if threads:
        return PageCheck(Verdict.OK, threads)
    if _looks_like_challenge(html.lower()):
        return PageCheck(Verdict.BLOCKED, reason=f"challenge page (HTTP {status})")
    if status != 200:
        return PageCheck(Verdict.ERROR, reason=f"HTTP {status}")
    return PageCheck(Verdict.LAYOUT, reason="page without Threads")


def classify_thread_page(status: int, html: str) -> PageCheck:
    """Judge a fetched Thread page, like `classify` does for a list page: 403/429 and challenge
    pages are blocks; a 200 page whose state holds a description (possibly empty) is ok (with the
    fresh Thread when the state has it), one
    without is a layout change; HTTP 410 (what a deleted Thread answers, verified 2026-12-04) is
    GONE; any other error status is an error."""
    if status in BLOCK_STATUSES:
        return PageCheck(Verdict.BLOCKED, reason=f"HTTP {status}")
    if status == 200:
        try:
            description, links = parse_description_links(html)
            try:
                thread: Thread | None = parse_thread_page(html)[0]
            except ParseError:  # a page with a description but no readable Thread
                thread = None
            return PageCheck(Verdict.OK, description=description, links=links, thread=thread)
        except ParseError as exc:
            reason = f"Thread page without description ({exc})"
    else:
        reason = f"HTTP {status}"
    if _looks_like_challenge(html.lower()):
        return PageCheck(Verdict.BLOCKED, reason=f"challenge page (HTTP {status})")
    if status == GONE_STATUS:
        return PageCheck(Verdict.GONE, reason=f"HTTP {status}")
    return PageCheck(Verdict.LAYOUT if status == 200 else Verdict.ERROR, reason=reason)
