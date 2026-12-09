"""Category white-/blacklist: config, category tree, startup resolution, URL, local filter."""

from __future__ import annotations

import dataclasses
import logging
import random
from typing import Any

import pytest

from ka_crawler.categories import resolve_categories, resolve_search_categories
from ka_crawler.client import KaClient, search_url
from ka_crawler.config import Categories, Config
from watchconfig import ConfigError
from ka_crawler.cycle import SearchReport, run_cycle
from ka_crawler.parser import ParseError, category_of_url, parse_category_tree
from ka_crawler.posting import post_key
from ka_crawler.store import Store

from .conftest import (
    FakeClock, Item, World, fixture_text, item, listing_html, listing_id, make_config,
    make_search, parse_config,
)
from .test_update import Scene, methods

ENV = {"TELEGRAM_BOT_TOKEN": "t"}
BIKE, SERVICES, TUTORING = 217, 280, 268  # categories of the fixture listings (all under 210/235)
AUTO_PARENT = 210  # "Auto, Rad & Boot": parent of 217 and 280
REAL_ESTATE, GARAGES = 195, 197  # "Immobilien" and its child "Garagen & Stellplätze"
TREE = parse_category_tree(fixture_text("category_tree.html"))


def resolved(include: tuple[int, ...] = (), exclude: tuple[int, ...] = ()) -> Categories:
    """Categories as `resolve_categories` leaves them, without any network."""
    return resolve_search_categories("Watch 'rad'", Categories(include, exclude), TREE)


def allowed_leaf_ids(cats: Categories) -> set[int]:
    return {c for c in TREE if cats.allows(c) and all(x.parent != c for x in TREE.values())}


def parsed(categories: Any) -> Categories:
    raw: dict[str, Any] = {"name": "a", "term": "b", "location_id": 1, "radius_km": 5}
    if categories != "absent":
        raw["categories"] = categories
    cfg = parse_config({"telegram": {"default_chat_id": 1}, "searches": [raw]}, ENV)
    return cfg.searches[0].categories


# ---- config -----------------------------------------------------------------------------
def test_lone_integer_is_a_one_element_list() -> None:
    assert parsed({"include": 210, "exclude": [223]}) == Categories((210,), (223,))


def test_absent_null_and_empty_mean_no_restriction() -> None:
    values: list[Any] = ["absent", None, {}, {"include": None, "exclude": []}]
    for value in values:
        assert parsed(value) == Categories()


def test_duplicate_ids_are_dropped() -> None:
    assert parsed({"include": [210, 210, 217]}).include == (210, 217)


def test_the_same_id_in_include_and_exclude_is_a_config_error() -> None:
    with pytest.raises(ConfigError) as exc:
        parsed({"include": [210, 217], "exclude": [217]})
    assert "217" in str(exc.value) and "both" in str(exc.value)


@pytest.mark.parametrize("categories", [
    {"include": True}, {"include": [True]}, {"include": "210"}, {"include": [1.5]},
    {"include": 0}, {"exclude": [-3]}, {"exclude": ["a"]}, {"include": {"a": 1}},
    {"whitelist": [1]}, [210], "210",
])
def test_invalid_categories_are_config_errors(categories: Any) -> None:
    with pytest.raises(ConfigError) as exc:
        parsed(categories)
    assert "Watch 'a'" in str(exc.value)


# ---- tree parsing -----------------------------------------------------------------------
def test_tree_fixture_is_parsed_with_names_and_parents() -> None:
    tree = parse_category_tree(fixture_text("category_tree.html"))
    assert len(tree) == 164
    assert (tree[210].name, tree[210].parent) == ("Auto, Rad & Boot", None)
    assert (tree[BIKE].name, tree[BIKE].parent) == ("Fahrräder & Zubehör", AUTO_PARENT)
    assert {c.id for c in tree.values() if c.parent == AUTO_PARENT} >= {216, 223, BIKE, SERVICES}


@pytest.mark.parametrize("page", ["", "<html><body>Hallo</body></html>", "<li><a>no id</a></li>"])
def test_a_page_without_categories_is_a_parse_error(page: str) -> None:
    with pytest.raises(ParseError):
        parse_category_tree(page)


@pytest.mark.parametrize(("url", "expected"), [
    ("https://www.kleinanzeigen.de/s-anzeige/x/3588464633-217-4260", 217),
    ("/s-anzeige/x/3588464633-217-4260?a=1", 217),
    ("https://www.kleinanzeigen.de/s-anzeige/x/3588464633", None),
    ("", None),
])
def test_category_of_url(url: str, expected: int | None) -> None:
    assert category_of_url(url) == expected


# ---- startup resolution -----------------------------------------------------------------
def resolve(w: World, *searches: Any) -> Config:
    return resolve_categories(make_config(*searches), KaClient(w.client, lambda s: None))


def tree_requests(w: World) -> int:
    return sum(1 for r in w.ka_requests if r.url.path == "/s-kategorie-baum.html")


def test_resolution_is_logged_with_names(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    cfg = resolve(World(), make_search(categories=Categories((AUTO_PARENT,), (SERVICES,))))
    cats = cfg.searches[0].categories
    assert cats.include == (AUTO_PARENT,) and cats.exclude == (SERVICES,)
    assert "categories include Auto, Rad & Boot (210)" in caplog.text
    assert "categories exclude Reparaturen & Dienstleistungen (280)" in caplog.text


def test_the_mode_is_logged_for_a_whitelist(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    resolve(World(), make_search(categories=Categories((BIKE,), ())))
    assert "rad: categories mode: only the included categories" in caplog.text
    assert "everything except" not in caplog.text


def test_the_mode_is_logged_for_a_plain_exclude(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    resolve(World(), make_search(categories=Categories((), (SERVICES,))))
    assert "rad: categories mode: everything except the excluded categories" in caplog.text
    assert "exception" not in caplog.text and "only the included" not in caplog.text


def test_the_mode_is_logged_with_included_exceptions(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    resolve(World(), make_search(categories=Categories((GARAGES,), (REAL_ESTATE,))))
    assert (
        "rad: categories mode: everything except the excluded categories, "
        "apart from the included exceptions" in caplog.text
    )


def test_include_only_is_a_whitelist_and_a_parent_covers_its_children() -> None:
    cats = resolved((AUTO_PARENT,))
    assert cats.allowed is not None and {AUTO_PARENT, BIKE, SERVICES, 216} <= cats.allowed
    assert not cats.allows(TUTORING) and cats.allows(None)
    assert cats.url_id == AUTO_PARENT


def test_exclude_only_is_a_blacklist_and_unknown_ids_pass() -> None:
    cats = resolved(exclude=(AUTO_PARENT,))
    assert cats.allowed is None and not cats.allows(BIKE) and not cats.allows(AUTO_PARENT)
    assert cats.allows(TUTORING) and cats.allows(99999) and cats.url_id is None


def test_an_included_child_beats_its_excluded_parent_as_an_exception() -> None:
    cats = resolved((GARAGES,), (REAL_ESTATE,))  # not a whitelist: everything else is shown
    assert cats.allows(GARAGES) and cats.allows(BIKE) and cats.allows(TUTORING)
    assert not cats.allows(REAL_ESTATE) and not cats.allows(203)  # 203: Mietwohnungen
    assert cats.url_id is None  # one include id, but filtered locally


def test_an_exception_plus_another_include_makes_a_whitelist() -> None:
    cats = resolved((GARAGES, BIKE), (REAL_ESTATE,))
    assert allowed_leaf_ids(cats) == {GARAGES, BIKE}
    assert cats.url_id is None  # two include ids
    assert not cats.allows(203) and not cats.allows(TUTORING)


def test_an_excluded_child_beats_its_included_parent() -> None:
    cats = resolved((AUTO_PARENT,), (SERVICES,))
    assert cats.allows(BIKE) and cats.allows(AUTO_PARENT) and not cats.allows(SERVICES)
    assert cats.url_id == AUTO_PARENT  # the site returns the parent, the rest is local


def test_a_child_include_alone_is_a_plain_whitelist() -> None:
    cats = resolved((BIKE,), (SERVICES,))  # SERVICES is not a parent of BIKE: no exception
    assert allowed_leaf_ids(cats) == {BIKE} and cats.url_id == BIKE


def children_of(parent: int) -> tuple[int, ...]:
    return tuple(c.id for c in TREE.values() if c.parent == parent)


def test_include_parent_with_every_child_excluded_leaves_nothing() -> None:
    with pytest.raises(ConfigError) as exc:  # 210 itself would remain in the set, but no leaf
        resolved((AUTO_PARENT,), children_of(AUTO_PARENT))
    assert "'rad'" in str(exc.value) and "leaves no category" in str(exc.value)


def test_excluding_everything_without_a_whitelist_leaves_nothing() -> None:
    with pytest.raises(ConfigError) as exc:
        resolved(exclude=tuple(c.id for c in TREE.values() if c.parent is None))
    assert "leaves no category" in str(exc.value)


def test_excluding_a_parent_but_including_one_child_leaves_that_child() -> None:
    assert allowed_leaf_ids(resolved((BIKE,), (AUTO_PARENT,))) >= {BIKE, TUTORING}


@pytest.mark.parametrize("categories", [Categories((99999,)), Categories(exclude=(99999,))])
def test_unknown_id_is_a_startup_error(categories: Categories) -> None:
    with pytest.raises(ConfigError) as exc:
        resolve(World(), make_search(categories=categories))
    assert "'rad'" in str(exc.value) and "99999" in str(exc.value)


@pytest.mark.parametrize(("status", "text"), [(403, "blocked"), (500, "oops"), (200, "<p>x</p>")])
def test_tree_failures_are_startup_errors(status: int, text: str) -> None:
    w = World()
    w.category_status, w.category_tree = status if status != 200 else None, text
    with pytest.raises(ConfigError) as exc:
        resolve(w, make_search(categories=Categories((BIKE,))))
    assert "categor" in str(exc.value)


# ---- URL --------------------------------------------------------------------------------
def url(page: int = 1, **kw: Any) -> str:
    return search_url(make_search(**kw), page).removeprefix("https://www.kleinanzeigen.de")


def test_one_include_id_goes_into_the_url_also_after_resolving() -> None:
    w = World()
    search = resolve(w, make_search(categories=Categories((AUTO_PARENT,)))).searches[0]
    assert search_url(search).endswith("/s-leipzig/rennrad/k0c210l4233r10?sortingField=SORTING_DATE")
    assert "/s-leipzig/seite:2/rennrad/k0c210l4233r10?" in search_url(search, 2)


def test_url_with_category_nationwide_and_without_city_name() -> None:
    nationwide = {"location": None, "location_id": None, "radius_km": None}
    cats = resolved((161,))
    assert url(2, categories=cats, term="halterung", **nationwide).startswith(
        "/s-seite:2/halterung/k0c161?")
    assert url(1, categories=cats, location=None).startswith("/s-rennrad/k0c161l4233r10?")


@pytest.mark.parametrize(("include", "exclude"), [
    ((BIKE, SERVICES), ()),  # several includes: local
    ((), (BIKE,)),  # exclude only
    ((GARAGES,), (REAL_ESTATE,)),  # a single include that is an exception
])
def test_url_is_unchanged_without_a_single_whitelist_include(
    include: tuple[int, ...], exclude: tuple[int, ...]
) -> None:
    assert url(categories=resolved(include, exclude)).startswith("/s-leipzig/rennrad/k0l4233r10?")


# ---- poll cycle: the local filter ---------------------------------------------------------
BIKE_AD, TUTOR_AD, SERVICE_AD = listing_id("private_vb"), listing_id("no_photos"), listing_id("top")


def world_with_three(*, extra: dict[str, int] | None = None) -> World:
    w = World()
    cats = {"private_vb": BIKE, "no_photos": TUTORING, "top": SERVICES, **(extra or {})}
    w.set_search(*(item(n, category=c) for n, c in cats.items()))
    for n in cats:
        w.add_listing(n)
    return w


def run(w: World, clock: FakeClock, store: Store, categories: Categories, **kw: Any) -> list[SearchReport]:
    cfg = resolve(w, make_search(categories=categories))
    w.ka_requests.clear()
    store.mark_seeded("rad")
    return run_cycle(cfg, store, w.client, clock=clock, sleep=clock.sleep,
                     rng=random.Random(1), out=lambda s: None, **kw)


def opened_ads(w: World) -> list[str]:
    return [p.rsplit("/", 1)[1].split("-")[0] for p in w.listing_requests()]


def posted_titles(w: World) -> str:
    return "\n".join(r.text for r in w.sent if r.json is not None and "text" in r.json)


@pytest.mark.parametrize(("categories", "opened"), [
    (Categories((BIKE,)), [BIKE_AD]),
    (Categories((BIKE, TUTORING)), [BIKE_AD, TUTOR_AD]),
    (Categories(exclude=(BIKE,)), [TUTOR_AD, SERVICE_AD]),
    (Categories((AUTO_PARENT,)), [BIKE_AD, SERVICE_AD]),  # parent covers children
    (Categories((AUTO_PARENT,), (SERVICES,)), [BIKE_AD]),  # the child exclude is more specific
    (Categories((BIKE,), (AUTO_PARENT,)), [BIKE_AD, TUTOR_AD]),  # exception to an excluded parent
    (Categories((BIKE, 235), (AUTO_PARENT,)), [BIKE_AD, TUTOR_AD]),  # whitelist with exception
    (Categories((BIKE, SERVICES), (TUTORING,)), [BIKE_AD, SERVICE_AD]),
    (Categories(), [BIKE_AD, TUTOR_AD, SERVICE_AD]),
])
def test_disallowed_listings_are_not_opened_nor_notified(
    store: Store, clock: FakeClock, categories: Categories, opened: list[str]
) -> None:
    w = world_with_three()
    run(w, clock, store, categories)
    assert sorted(opened_ads(w)) == sorted(opened)
    assert len(w.listing_requests()) == len(opened)


def test_skipped_listings_are_stored_as_known_non_matches_and_stay_quiet(
    store: Store, clock: FakeClock
) -> None:
    w = world_with_three()
    reports = run(w, clock, store, Categories((BIKE,)))
    assert reports[0].seen == 3 and reports[0].opened == 1
    rec = store.get("rad", TUTOR_AD)
    assert rec is not None and rec.matched is False and not rec.notified
    stored = (rec.teaser_hash, rec.desc_hash)
    sent = len(w.sent)
    clock.advance(10_000)
    run(w, clock, store, Categories((BIKE,)))  # state stable: nothing new is opened or sent
    assert len(w.sent) == sent and opened_ads(w) == []
    again = store.get("rad", TUTOR_AD)
    assert again is not None and (again.teaser_hash, again.desc_hash) == stored


def test_skipped_listings_stop_paging_at_the_next_poll(store: Store, clock: FakeClock) -> None:
    w = World()
    first = [item("private_vb", category=BIKE), item("no_photos", category=TUTORING)]
    w.set_search(*first)
    w.set_search(Item("1", category=TUTORING), Item("2", category=TUTORING), page=2)
    w.add_listing("private_vb")
    w.add_listing("no_photos")
    cats = Categories((BIKE,))
    run(w, clock, store, cats)  # page 1 ends in an unknown listing: page 2 is read as well
    assert any("seite:2" in r.url.path for r in w.ka_requests)
    assert store.get("rad", "2") is not None  # skipped, but stored
    clock.advance(10_000)
    run(w, clock, store, cats)
    assert not any("seite:2" in r.url.path for r in w.ka_requests)  # tail is known now


def test_a_listing_moved_into_an_allowed_category_is_looked_at_again(
    store: Store, clock: FakeClock
) -> None:
    w = world_with_three()
    cats = Categories((BIKE,))
    run(w, clock, store, cats)
    assert opened_ads(w) == [BIKE_AD]
    w.set_search(item("private_vb", category=BIKE), item("no_photos", category=BIKE),
                 item("top", category=SERVICES))
    w.listings[TUTOR_AD] = listing_html("no_photos").replace("3587590928-268-", "3587590928-217-")
    clock.advance(10_000)
    run(w, clock, store, cats)
    assert opened_ads(w) == [TUTOR_AD]  # the listing page decides: it now says category 217
    assert store.get("rad", TUTOR_AD).matched is True  # type: ignore[union-attr]


def test_a_notified_listing_is_left_alone_when_its_category_becomes_disallowed(
    store: Store, clock: FakeClock
) -> None:
    w = world_with_three()
    run(w, clock, store, Categories((BIKE,)))
    before = store.get("rad", BIKE_AD)
    assert before is not None and before.notified
    clock.advance(10_000)
    run(w, clock, store, Categories(exclude=(BIKE,)))
    after = store.get("rad", BIKE_AD)
    assert after == before
    assert BIKE_AD not in opened_ads(w)


def test_a_partly_sent_listing_is_not_skipped_by_the_category_rule(store: Store, clock: FakeClock) -> None:
    w = world_with_three()
    store.save("rad", BIKE_AD, teaser_hash="old", desc_hash="d", matched=True, notified=False)
    store.posts.set_progress(post_key("rad", BIKE_AD), True, 0, (7,))
    run(w, clock, store, Categories(exclude=(BIKE,)))
    assert opened_ads(w)[:1] == [BIKE_AD]  # handled by the normal path, as with any filter


def test_dry_run_filters_too_and_prints_only_allowed(store: Store, clock: FakeClock) -> None:
    w = world_with_three()
    out: list[str] = []
    cfg = resolve(w, make_search(categories=Categories((BIKE,))))
    w.ka_requests.clear()
    run_cycle(cfg, store, w.client, clock=clock, sleep=clock.sleep, dry_run=True,
              rng=random.Random(1), out=out.append)
    assert opened_ads(w) == [BIKE_AD] and w.sent == []
    assert sum("MATCH" in line for line in out) == 1


def test_a_url_without_a_category_id_passes() -> None:
    assert resolved((BIKE,)).allows(None) and resolved(exclude=(BIKE,)).allows(None)
    assert category_of_url("https://www.kleinanzeigen.de/s-anzeige/x/12345") is None


# ---- watched listings -------------------------------------------------------------------
def exclude_bikes(s: Scene) -> None:
    s.cfg = dataclasses.replace(
        s.cfg, searches=(dataclasses.replace(s.cfg.searches[0], categories=resolved(exclude=(BIKE,))),)
    )


def test_a_watched_listing_whose_category_gets_excluded_stays(store: Store, clock: FakeClock) -> None:
    s = Scene(store, clock)
    s.cycle()
    s.watch()
    n = len(s.w.sent)
    rows = s.rows()
    exclude_bikes(s)
    s.cycle()
    assert "deleteMessage" not in methods(s.since(n))
    rec = s.rec()
    assert rec.watched and rec.notified and rec.matched is True and s.rows() == rows


@pytest.mark.parametrize(
    "match", [{"none": ["defekt"]}, {"price": {"max": 100}}], ids=["keyword", "price"]
)
def test_a_watched_listing_in_an_excluded_category_is_deleted_when_another_rule_fails(
    store: Store, clock: FakeClock, match: dict[str, Any]
) -> None:
    s = Scene(store, clock, match=match, price="50 €")
    s.cycle()
    s.watch()
    exclude_bikes(s)
    n = len(s.w.sent)
    # the price stays as it was where it is not what fails: a price change would be told
    s.set(desc="jetzt defekt", price="500 €" if "price" in match else "50 €")
    s.cycle()
    if "price" in match:  # the change of price is told: the Post comes back for its notice
        assert methods(s.since(n))[0] == "deleteMessages"
        return
    assert set(methods(s.since(n))) == {"deleteMessages"}
    rec = s.rec()
    assert rec.watched and not rec.notified and rec.matched is False and s.rows() == []


def test_ad_type_combines_with_a_category_url_id_and_paging():
    from ka_crawler.config import Categories

    search = make_search(ad_type="seek", categories=Categories(include=(210,), url_id=210))
    assert search_url(search).endswith(
        "/s-leipzig/anzeige:gesuche/rennrad/k0c210l4233r10?sortingField=SORTING_DATE")
    assert "/s-leipzig/anzeige:gesuche/seite:2/rennrad/k0c210l4233r10?" in search_url(search, 2)
