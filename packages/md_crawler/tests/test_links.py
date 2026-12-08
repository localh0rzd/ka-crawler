"""Ellipsized links in a description are shown as the URL they finally lead to: the parser
puts the target URL in the text, the cycle resolves it (once, stored) and swaps it in."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from tgpost import Poster
from tgpost.testing import FakeClock, FakeTelegram
from watchconfig import MatchRule

from md_crawler.config import Config, Watch
from md_crawler.cycle import MdState, run_cycle, run_recheck
from md_crawler.parser import html_to_text, html_to_text_links
from md_crawler.posting import post_key
from md_crawler.store import Store
from md_crawler.testing import CHAT, FakeMydealz, thread_json

VISIT = "https://www.mydealz.de/visit/threaddesc/2890141/12509509"
STEAM = "https://store.steampowered.com/app/2994800/"
BUTTON = (
    '<button class="link" data-handler="c-link" data-c-link="{&quot;path&quot;:'
    '&quot; visit threaddesc 2890141 12509509&quot;}">store.steampowered.com/app&hellip;00/</button>'
)
ANCHOR = '<a href="https://www.mydealz.de/share-deal/2890108" class="link">mydealz.de/sha&hellip;108</a>'


# ---- parser ----------------------------------------------------------------------------------


def test_an_ellipsized_button_becomes_its_target_url():
    text, links = html_to_text_links(f"<p>Gratis auf {BUTTON} heute</p>")
    assert text == f"Gratis auf {VISIT} heute" and links == (VISIT,)


def test_a_button_path_keeps_its_fragment():
    html = ('<button data-c-link="{&quot;path&quot;:&quot; visit threaddesc 1 2#idealo_3&quot;}">'
            'idealo.de/pre&hellip;3</button>')
    assert html_to_text_links(html) == (
        "https://www.mydealz.de/visit/threaddesc/1/2#idealo_3",
        ("https://www.mydealz.de/visit/threaddesc/1/2#idealo_3",),
    )


def test_an_ellipsized_anchor_becomes_its_href_and_a_relative_one_is_made_absolute():
    text, links = html_to_text_links(f'<p>{ANCHOR}</p><p><a href="/share-deal/7">x&hellip;7</a></p>')
    assert text == "https://www.mydealz.de/share-deal/2890108\n\nhttps://www.mydealz.de/share-deal/7"
    assert links == ("https://www.mydealz.de/share-deal/2890108", "https://www.mydealz.de/share-deal/7")


def test_an_ellipsized_cloak_link_is_handled_like_a_c_link():
    html = ('<button data-handler="cloak-link" data-cloak-link="{&quot;path&quot;:'
            '&quot; profile Cpt.Yesterday deals&quot;}">Cpt.Yeste&hellip;</button>')
    assert html_to_text_links(html)[1] == ("https://www.mydealz.de/profile/Cpt.Yesterday/deals",)


def test_links_that_are_not_ellipsized_keep_their_text():
    html = ('<p><a href="https://www.mydealz.de/share-deal/5">Amazon</a> '
            '<strong>19,99€ inkl. Versand.</strong></p>'
            '<button data-c-link="{&quot;path&quot;:&quot; visit x 1&quot;}">Zum Shop</button>')
    text, links = html_to_text_links(html)
    assert text == "Amazon 19,99€ inkl. Versand.\nZum Shop" and links == ()
    assert html_to_text(html) == text


def test_the_same_target_is_listed_once():
    assert html_to_text_links(f"<p>{ANCHOR}</p><p>{ANCHOR}</p>")[1] == (
        "https://www.mydealz.de/share-deal/2890108",)


# ---- cycle -----------------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "state.db")


def cfg() -> Config:
    return Config((Watch("all", CHAT, MatchRule(), True),), admin_chat_id=99)


def sent_text(tg: FakeTelegram) -> str:
    return json.dumps([r.json or r.media for r in tg.sent], ensure_ascii=False)


def run(site: FakeMydealz, store: Store, poster: Poster, clock: FakeClock | None = None):
    return run_cycle(cfg(), store, site.client, poster=poster, sleep=(clock or FakeClock()).sleep)


def test_a_new_thread_is_posted_with_the_final_url_of_its_link(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.links["/visit/threaddesc/2890141/12509509"] = STEAM.rstrip("/")
    site.threads = [thread_json(1)]
    site.descriptions["1"] = f"<p>Gratis: {BUTTON}</p>"
    run(site, store, poster)
    text = sent_text(tg)
    assert "https://shop.example" not in text and "/visit/" not in text
    assert f"{STEAM.rstrip('/')}?ascsubtag=0" in text and "steampowered.com/app&hellip" not in text
    assert [r.url.path for r in site.link_requests] == ["/visit/threaddesc/2890141/12509509"]


def test_the_pause_before_a_link_is_the_polite_one(
    site: FakeMydealz, store: Store, poster: Poster
):
    site.threads = [thread_json(1)]
    site.descriptions["1"] = f"<p>{ANCHOR}</p>"
    clock = FakeClock()
    slept: list[float] = []
    run_cycle(cfg(), store, site.client, poster=poster,
              sleep=lambda s: (slept.append(s), clock.sleep(s))[1])
    assert len(slept) == 2 and all(2.0 <= s <= 5.0 for s in slept)  # Thread page, then the link


def test_a_resolved_link_is_never_requested_again_and_a_recheck_sees_no_change(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.threads = [thread_json(1)]
    site.descriptions["1"] = f"<p>{ANCHOR}</p>"
    run(site, store, poster)
    store.on_hearted(post_key("all", "1"), True)
    first = sent_text(tg)
    assert "?ascsubtag=0" in first
    n = len(tg.sent)
    wall = 1_800_000_000.0
    for _ in range(2):  # the affiliate tag would change if it were requested again
        run_recheck(cfg(), store, site.client, poster=poster, now=lambda: wall,
                    sleep=FakeClock().sleep, state=MdState())
        wall += 100 * 86400
    assert len(site.link_requests) == 1
    assert len(tg.sent) == n  # no edit: the description is the same


def test_a_second_thread_with_the_same_link_reuses_the_stored_resolution(
    site: FakeMydealz, store: Store, poster: Poster
):
    site.threads = [thread_json(2), thread_json(1)]
    site.descriptions["1"] = site.descriptions["2"] = f"<p>{ANCHOR}</p>"
    run(site, store, poster)
    assert len(site.link_requests) == 1


def test_a_failing_link_shows_its_target_url_is_not_stored_and_posting_goes_on(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, caplog: pytest.LogCaptureFixture
):
    site.link_blocked.add("/share-deal/2890108")
    site.threads = [thread_json(1)]
    site.descriptions["1"] = f"<p>Siehe {ANCHOR}</p>"
    with caplog.at_level(logging.WARNING):
        report = run(site, store, poster)
    assert "Siehe https://www.mydealz.de/share-deal/2890108" in sent_text(tg)
    assert report.posted == 1 and report.retry_after is None and report.errors == []
    assert store.resolved_link("https://www.mydealz.de/share-deal/2890108") is None
    assert "could not resolve" in caplog.text


def test_a_link_that_cannot_be_requested_is_tried_again_in_the_next_cycle(
    site: FakeMydealz, store: Store, poster: Poster
):
    site.link_blocked.add("/share-deal/2890108")
    site.threads = [thread_json(1)]
    site.descriptions["1"] = f"<p>{ANCHOR}</p>"
    run(site, store, poster)
    site.link_blocked.clear()
    store.make_rechecks_due()
    target = "https://www.mydealz.de/share-deal/2890108"
    assert store.resolved_link(target) is None and len(site.link_requests) == 1
    site.threads = [thread_json(2), *site.threads]
    site.descriptions["2"] = f"<p>{ANCHOR}</p>"
    run(site, store, poster)
    assert len(site.link_requests) == 2 and store.resolved_link(target) is not None


def test_a_non_2xx_final_status_still_gives_the_final_url(
    site: FakeMydealz, store: Store, poster: Poster
):
    site.links["/share-deal/2890108"] = "https://gone.example/x"
    site.threads = [thread_json(1)]
    site.descriptions["1"] = f"<p>{ANCHOR}</p>"
    run(site, store, poster)
    assert store.resolved_link("https://www.mydealz.de/share-deal/2890108") == (
        "https://gone.example/x?ascsubtag=0")


def test_a_thread_that_does_not_match_costs_no_link_request_a_matching_one_gets_its_link_resolved(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    config = Config((Watch("w", CHAT, MatchRule(all=("Steam",)), True),), admin_chat_id=99)
    site.threads = [thread_json(2), thread_json(1)]
    site.descriptions["2"] = f"<p>Nichts passendes {ANCHOR}</p>"
    site.descriptions["1"] = f"<p>Steam: {BUTTON}</p>"
    site.links["/visit/threaddesc/2890141/12509509"] = STEAM.rstrip("/")
    report = run_cycle(config, store, site.client, poster=poster, sleep=FakeClock().sleep)
    assert report.posted == 1
    assert [r.url.path for r in site.link_requests] == ["/visit/threaddesc/2890141/12509509"]
    assert f"{STEAM.rstrip('/')}?ascsubtag=0" in sent_text(tg)
    assert store.resolved_link("https://www.mydealz.de/share-deal/2890108") is None
