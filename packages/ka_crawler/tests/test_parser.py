"""Secondary seam: parsers against real saved Kleinanzeigen pages."""

import pytest

from ka_crawler.parser import (
    ParseError, looks_like_challenge, parse_listing_page, parse_price, parse_search_page,
)

from .conftest import fixture_text, with_reserved


def test_search_page_yields_stubs():
    page = parse_search_page(fixture_text("search_results.html"))
    assert not page.no_results
    assert len(page.stubs) >= 20
    stub = next(s for s in page.stubs if s.ad_id == "3588464633")
    assert stub.title == "Triban RC 100 Rennrad silber"
    assert stub.url == (
        "https://www.kleinanzeigen.de/s-anzeige/triban-rc-100-rennrad-silber/3588464633-217-4260"
    )
    assert stub.teaser.startswith("Ich verkaufe hier mein Triban")
    assert not stub.is_top
    assert len({s.ad_id for s in page.stubs}) == len(page.stubs)


def test_search_page_flags_top_ads():
    page = parse_search_page(fixture_text("search_results.html"))
    assert [s.ad_id for s in page.stubs if s.is_top] == ["3455551834"]


def test_no_results_page():
    page = parse_search_page(fixture_text("search_empty.html"))
    assert page.stubs == []
    assert page.no_results


def test_regular_results_page_is_not_no_results():
    assert not parse_search_page(fixture_text("search_results.html")).no_results


def test_listing_with_photos_and_vb_price():
    lst = parse_listing_page(fixture_text("listing_private_vb.html"))
    assert lst.ad_id == "3588464633"
    assert lst.title == "Triban RC 100 Rennrad silber"
    assert lst.price_amount == 175.0
    assert lst.price_text == "175 € VB"
    assert lst.negotiable
    assert lst.seller_type == "private"
    assert lst.location == "04107 Leipzig - Leipzig, Zentrum"
    assert lst.description.startswith("Ich verkaufe hier mein Triban RC 100")
    assert "\n- Modell: Triban RC 100\n" in lst.description  # <br> became newlines
    assert len(lst.photo_urls) == 3
    assert all(u.startswith("https://img.kleinanzeigen.de/api/v1/prod-ads/images/") for u in lst.photo_urls)
    assert len(set(lst.photo_urls)) == 3


def test_reserved_flag_comes_from_show_paused_veil():
    page = fixture_text("listing_private_vb.html")
    assert not parse_listing_page(page).reserved
    assert parse_listing_page(with_reserved(page)).reserved


def test_commercial_listing():
    lst = parse_listing_page(fixture_text("listing_commercial.html"))
    assert lst.seller_type == "commercial"
    assert lst.price_amount == 3999.0
    assert "50/34-Kurbel" in lst.description  # HTML entities unescaped


def test_zu_verschenken_has_no_numeric_price():
    lst = parse_listing_page(fixture_text("listing_zu_verschenken.html"))
    assert lst.price_amount is None
    assert lst.price_text == "Zu verschenken"


def test_listing_without_price_element():
    lst = parse_listing_page(fixture_text("listing_free.html"))
    assert lst.price_amount is None
    assert lst.price_text == ""


def test_listing_without_photos():
    lst = parse_listing_page(fixture_text("listing_no_photos.derived.html"))
    assert lst.photo_urls == []
    assert lst.title.startswith("Nachhilfe")


@pytest.mark.parametrize(("fixture", "shipping"), [
    ("listing_commercial.html", "shippable"),
    ("listing_private_vb.html", "pickup_only"),
    ("listing_zu_verschenken.html", "pickup_only"),
    ("listing_top.html", None),  # the span is blank
    ("listing_no_photos.derived.html", None),  # the span is blank
    ("listing_free.html", None),  # no span at all
])
def test_shipping_comes_from_the_boxedarticle_span(fixture: str, shipping: str | None):
    assert parse_listing_page(fixture_text(fixture)).shipping == shipping


def test_listing_page_without_expected_markup_raises():
    with pytest.raises(ParseError):
        parse_listing_page("<html><body>hello</body></html>")


@pytest.mark.parametrize(
    ("text", "amount", "vb"),
    [("1.250 € VB", 1250.0, True), ("49,50 €", 49.5, False), ("Zu verschenken", None, False),
     ("VB", None, True), ("", None, False)],
)
def test_parse_price(text, amount, vb):
    assert parse_price(text) == (amount, vb)


def test_challenge_detection():
    assert looks_like_challenge(fixture_text("captcha.html"))
    assert not looks_like_challenge(fixture_text("search_results.html"))
    assert not looks_like_challenge(fixture_text("listing_private_vb.html"))


def test_duplicate_photos_are_dropped_even_when_the_src_is_html_escaped():
    gallery = (
        '<div class="galleryimage-element"><img src="https://img.kleinanzeigen.de/a?x=1&amp;amp;y=2"></div>'
        '<div class="galleryimage-element"><img src="https://img.kleinanzeigen.de/a?x=1&amp;amp;y=2"></div>'
    )
    page = fixture_text("listing_no_photos.derived.html").replace("</body>", gallery + "</body>")
    assert parse_listing_page(page).photo_urls == ["https://img.kleinanzeigen.de/a?x=1&y=2"]


def test_listing_whose_description_mentions_captcha_is_not_a_challenge():
    from .conftest import listing_html, with_description

    page = with_description(
        listing_html("private_vb"), "Access denied? Kein Captcha, ich bin kein Roboter, are you a human?"
    )
    assert not looks_like_challenge(page)
    listing = parse_listing_page(page)
    assert "Captcha" in listing.description


def test_search_page_mentioning_captcha_in_a_teaser_is_not_a_challenge():
    from .conftest import Item, search_page

    page = search_page([Item("123", title="Captcha Access denied", teaser="ich bin kein roboter")])
    assert not looks_like_challenge(page)
    assert looks_like_challenge("<html><body>Access denied</body></html>")
