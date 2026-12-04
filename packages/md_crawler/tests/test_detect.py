"""Detection seam: status code and page in, ok / blocked / layout change out."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from md_crawler.detect import Verdict, classify


def test_the_normal_alles_page_is_ok_although_it_carries_a_recaptcha_sitekey(
    fixture_text: Callable[[str], str],
):
    html = fixture_text("alles.html")
    assert "recaptcha" in html.lower()  # on every normal page: must not count as a challenge
    result = classify(200, html)
    assert result.verdict is Verdict.OK
    assert len(result.threads) == 30


@pytest.mark.parametrize("status", [403, 429])
def test_http_403_and_429_are_blocked(status: int):
    assert classify(status, "").verdict is Verdict.BLOCKED


def test_a_challenge_page_is_blocked(fixture_text: Callable[[str], str]):
    """`challenge.html` is a derived Cloudflare-style interstitial, not a capture (no block
    was provoked on the live site)."""
    assert classify(200, fixture_text("challenge.html")).verdict is Verdict.BLOCKED


def test_a_page_that_loads_but_yields_no_threads_is_a_layout_change(
    fixture_text: Callable[[str], str],
):
    """`alles_layout_broken.html` is derived from `alles.html` (component renamed)."""
    result = classify(200, fixture_text("alles_layout_broken.html"))
    assert result.verdict is Verdict.LAYOUT and result.threads == ()


def test_a_page_that_merely_mentions_a_captcha_is_not_a_challenge(
    fixture_text: Callable[[str], str],
):
    # normal content plus a challenge-like word: still the normal page
    html = fixture_text("alles.html") + "<p>Just a moment... verify you are human</p>"
    assert classify(200, html).verdict is Verdict.OK
