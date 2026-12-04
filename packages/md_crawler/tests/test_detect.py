"""Detection seam: status code and page in, ok / blocked / layout change out."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from md_crawler.detect import Verdict, classify, classify_thread_page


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


@pytest.mark.parametrize("status", [200, 403, 503])
def test_a_challenge_page_is_blocked_whatever_its_status(status: int, fixture_text: Callable[[str], str]):
    """`challenge.html` is a derived Cloudflare-style interstitial, not a capture (no block
    was provoked on the live site). Cloudflare serves its challenge with 403 or 503."""
    assert classify(status, fixture_text("challenge.html")).verdict is Verdict.BLOCKED


def test_a_plain_server_error_is_neither_blocked_nor_a_layout_change():
    check = classify(503, "<html><body>Service Unavailable</body></html>")
    assert check.verdict is Verdict.ERROR and "503" in check.reason


def test_a_page_with_just_access_denied_text_is_a_layout_change():
    assert classify(200, "<html><body><h1>Access denied</h1></body></html>").verdict \
        is Verdict.LAYOUT


def test_a_cloudflare_attention_required_page_is_blocked():
    html = "<html><title>Attention Required! | Cloudflare</title><body>Access denied</body></html>"
    assert classify(200, html).verdict is Verdict.BLOCKED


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


def test_a_real_thread_page_is_ok_with_its_description(fixture_text: Callable[[str], str]):
    result = classify_thread_page(200, fixture_text("thread_deal.html"))
    assert result.verdict is Verdict.OK and result.description.startswith("Für 4,09 €")


@pytest.mark.parametrize("status", [403, 429])
def test_a_thread_page_403_or_429_is_blocked(status: int):
    assert classify_thread_page(status, "").verdict is Verdict.BLOCKED


@pytest.mark.parametrize("status", [200, 403, 503])
def test_a_challenge_served_for_a_thread_page_is_blocked(
    status: int, fixture_text: Callable[[str], str]
):
    assert classify_thread_page(status, fixture_text("challenge.html")).verdict is Verdict.BLOCKED


def test_a_thread_page_without_state_is_a_layout_change_and_other_errors_are_errors():
    assert classify_thread_page(200, "<html>hi</html>").verdict is Verdict.LAYOUT
    assert classify_thread_page(404, "<html>weg</html>").verdict is Verdict.ERROR
    assert classify_thread_page(500, "").verdict is Verdict.ERROR


def test_a_thread_page_carries_the_fresh_thread(fixture_text: Callable[[str], str]):
    result = classify_thread_page(200, fixture_text("thread_expired.html"))
    assert result.verdict is Verdict.OK and result.thread is not None
    assert result.thread.is_expired and result.description


def test_a_deleted_thread_answers_410_and_is_gone(fixture_text: Callable[[str], str]):
    # live answer for deleted Thread 1500003, 2026-12-04 (the page carries a recaptcha sitekey)
    result = classify_thread_page(410, fixture_text("thread_deleted.html"))
    assert result.verdict is Verdict.GONE


def test_a_challenge_served_with_410_is_still_a_block(fixture_text: Callable[[str], str]):
    assert classify_thread_page(410, fixture_text("challenge.html")).verdict is Verdict.BLOCKED
