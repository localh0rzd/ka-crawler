"""Parser seam: page HTML in, Threads out (fixtures saved from the live site, 2026-12-04)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from md_crawler.models import PLACEHOLDER_SLUG
from md_crawler.testing import alles_page, thread_json
from md_crawler.parser import (
    ParseError,
    html_to_text,
    image_url,
    parse_description,
    parse_thread_page,
    parse_threads,
)


def test_alles_page_yields_all_thirty_threads_newest_first(fixture_text: Callable[[str], str]):
    threads = parse_threads(fixture_text("alles.html"))
    assert len(threads) == 30
    assert threads[0].thread_id == "2888968"
    assert len({t.thread_id for t in threads}) == 30


def test_a_deal_has_every_field_of_the_facts_table(fixture_text: Callable[[str], str]):
    t = parse_threads(fixture_text("alles.html"))[0]
    assert t.thread_id == "2888968"
    assert t.title.startswith("Ab 07.12. | Joybuy Technik Deals")
    assert t.title_slug.startswith("joybuy-technik-deals-zu-weihnachten")
    assert t.type == "Deal"
    assert t.price == 51.99
    assert t.next_best_price == 64.25
    assert t.percentage == 0
    assert t.shipping_free is False and t.shipping_price is None
    assert t.temperature == 0
    assert t.is_hot is False and t.is_expired is False and t.is_gone is False
    assert t.deleted_at is None
    assert t.published_at == 1796384937
    assert t.merchant_name == "Joybuy"
    assert t.group_name == "Elektronik" and t.group_url_name == "elektronik"
    assert t.voucher_code == "JD10OFF"
    assert t.is_local is False and t.is_national is False
    assert t.description.startswith("Moin allerseits.")  # the list teaser only
    assert t.link == (
        "https://www.mydealz.de/deals/joybuy-technik-deals-zu-weihnachten-zb-xiaomi-redmi-watch-6-"
        "lite-5199eur-codes-mit-7-ab-69-eur-19-ab-159-eur-30-ab-199eur-2888968"
    )
    assert t.main_image is not None
    assert (t.main_image.path, t.main_image.name) == ("threads/raw/phA5p", "2888968_1")


def test_shipping_cost_and_free_shipping_are_told_apart(fixture_text: Callable[[str], str]):
    by_id = {t.thread_id: t for t in parse_threads(fixture_text("alles.html"))}
    assert (by_id["2889032"].shipping_free, by_id["2889032"].shipping_price) == (False, 4)
    assert by_id["2889024"].shipping_free is True


def test_a_thread_without_price_or_old_price_has_none(fixture_text: Callable[[str], str]):
    by_id = {t.thread_id: t for t in parse_threads(fixture_text("alles.html"))}
    assert by_id["2889018"].price is None
    assert by_id["2889024"].next_best_price is None
    assert by_id["2888999"].price == 0 and by_id["2888999"].is_local is True


def test_a_thread_without_image_has_no_main_image(fixture_text: Callable[[str], str]):
    [t] = parse_threads(fixture_text("thread_no_image.html"))
    assert t.thread_id == "2888974"
    assert t.type == "Discussion"
    assert t.main_image is None
    assert t.price is None and t.merchant_name is None
    assert image_url(t) is None


def test_a_thread_without_a_title_slug_links_with_the_placeholder_slug():
    [t] = parse_threads(alles_page(thread_json(5, titleSlug="")))
    assert t.link == f"https://www.mydealz.de/deals/{PLACEHOLDER_SLUG}-5"


def test_a_page_without_threads_yields_an_empty_list():
    assert parse_threads("<html><body><p>nothing</p></body></html>") == []


def test_the_image_url_is_built_from_main_image(fixture_text: Callable[[str], str]):
    t = parse_threads(fixture_text("alles.html"))[0]
    assert image_url(t) == (
        "https://static.mydealz.de/threads/raw/phA5p/2888968_1/re/1024x1024/qt/60/2888968_1.jpg"
    )


def test_a_deal_page_gives_its_description_as_plain_text(fixture_text: Callable[[str], str]):
    # live Deal page 2889135, 2026-12-04: threadDetail.threadDetails.preparedHtmlDescription
    assert parse_description(fixture_text("thread_deal.html")) == (
        "Für 4,09 € gibt es gerade bei Thalia das Buch per Abholung")


def test_a_voucher_page_gives_its_description_with_line_breaks_and_without_tags(
    fixture_text: Callable[[str], str],
):
    text = parse_description(fixture_text("thread_voucher.html"))  # live page 2889141
    assert text.startswith("Das Bremer Weinkolleg hat einen Nikolausdeal bis Sonntag 23:59 Uhr")
    assert "versandkostenfrei!\n\nMit dabei sind z.B.:\n\nEin sehr schöner halbtrockener Riesling" in text
    assert "für 6,95€\nbremer-weinkolleg.de/weingut-pfannebecker/werkstoff-2025/102058-2025\n" in text
    assert "<" not in text and "data-c-link" not in text and "&quot;" not in text
    assert "\n\n\n" not in text and text == text.strip()


def test_html_becomes_text_paragraphs_and_breaks_are_lines_and_entities_are_unescaped():
    html = "<p>Tom &amp; Jerry &lt;3 &quot;gut&quot;&nbsp;&euro;</p><p>Zeile 1<br>Zeile 2<br/><br/><br/>X</p>"
    assert html_to_text(html) == 'Tom & Jerry <3 "gut" €\n\nZeile 1\nZeile 2\n\nX'
    assert html_to_text("<ul><li>a</li><li>b <b>fett</b></li></ul>") == "a\nb fett"
    assert html_to_text("") == ""


def test_a_thread_without_a_description_has_an_empty_one():
    page = '<script>window.__INITIAL_STATE__ = {"threadDetail": {"threadDetails": {}}};</script>'
    assert parse_description(page) == ""


@pytest.mark.parametrize("page", [
    "<html>nothing</html>",
    "<script>window.__INITIAL_STATE__ = {\"other\": 1};</script>",
    "<script>window.__INITIAL_STATE__ = {broken</script>",
])
def test_a_page_without_the_thread_state_is_a_parse_error(page: str):
    with pytest.raises(ParseError):
        parse_description(page)


def test_alles_page_2_yields_thirty_other_threads(fixture_text: Callable[[str], str]):
    page1 = {t.thread_id for t in parse_threads(fixture_text("alles.html"))}
    page2 = parse_threads(fixture_text("alles_page2.html"))
    assert len(page2) == 30 and len({t.thread_id for t in page2}) == 30
    assert page1.isdisjoint(t.thread_id for t in page2)


def test_hot_page_yields_thirty_threads_with_temperatures(fixture_text: Callable[[str], str]):
    threads = parse_threads(fixture_text("hot.html"))
    assert len(threads) == 30
    assert all(t.temperature >= 0 for t in threads) and any(t.is_hot for t in threads)


def test_a_thread_page_gives_the_fresh_thread_and_its_description(
    fixture_text: Callable[[str], str],
):
    # live Deal page 2889135, 2026-12-04: threadDetail holds the Thread itself
    t, description = parse_thread_page(fixture_text("thread_deal.html"))
    assert t.thread_id == "2889135" and t.title.startswith("Der Spurenfinder")
    assert t.price == 4.09 and not t.is_expired and not t.is_gone
    assert description.startswith("Für 4,09 €")
    assert t.main_image is not None and t.link == "https://www.mydealz.de/deals/der-spurenfinder-buch-2889135"


def test_an_expired_thread_page_says_so(fixture_text: Callable[[str], str]):
    # live page of Thread 1500000 (a Deal from 2016 that has long expired), 2026-12-04
    t, _ = parse_thread_page(fixture_text("thread_expired.html"))
    assert t.thread_id == "1500000" and t.is_expired and t.voucher_code == "PSUPERTECH10"
    assert t.temperature == 195.96


def test_a_deleted_thread_page_has_no_thread(fixture_text: Callable[[str], str]):
    # live answer for deleted Thread 1500003: HTTP 410 and a page without threadDetail
    with pytest.raises(ParseError):
        parse_thread_page(fixture_text("thread_deleted.html"))


@pytest.mark.parametrize(("name", "group", "url_name"), [
    ("thread_deal.html", "Kultur & Freizeit", "kultur-freizeit"),
    ("thread_voucher.html", "Lebensmittel & Haushalt", "food"),
    ("thread_expired.html", "Gaming", "gaming"),
])
def test_a_thread_page_gives_the_default_group_of_its_groups_array(
    fixture_text: Callable[[str], str], name: str, group: str, url_name: str,
):
    # live pages have no `mainGroup`; the main group is the entry of `groups` with isDefault
    t, _ = parse_thread_page(fixture_text(name))
    assert t.group_name == group and t.group_url_name == url_name
