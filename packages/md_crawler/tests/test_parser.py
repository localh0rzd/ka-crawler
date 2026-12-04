"""Parser seam: page HTML in, Threads out (fixtures saved from the live site, 2026-12-04)."""

from __future__ import annotations

from collections.abc import Callable

from md_crawler.parser import image_url, parse_threads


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
    assert t.link == "https://www.mydealz.de/share-deal/2888968"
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


def test_a_page_without_threads_yields_an_empty_list():
    assert parse_threads("<html><body><p>nothing</p></body></html>") == []


def test_the_image_url_is_built_from_main_image(fixture_text: Callable[[str], str]):
    t = parse_threads(fixture_text("alles.html"))[0]
    assert image_url(t) == (
        "https://static.mydealz.de/threads/raw/phA5p/2888968_1/re/1024x1024/qt/60/2888968_1.jpg"
    )
