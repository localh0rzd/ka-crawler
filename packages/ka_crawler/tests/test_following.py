"""Following outlives the Watch: Hearted listings are re-checked on `hearted_interval`, whatever
the schedule of their searches and whatever happens to the Watch that posted them."""

from __future__ import annotations

from dataclasses import replace

import pytest
from watchconfig import ConfigError

from ka_crawler.config import DEFAULT_INTERVAL, Config, parse_kleinanzeigen
from ka_crawler.cycle import RuntimeState
from ka_crawler.posting import SOURCE, post_key
from tgpost import removed_watch

from ka_crawler.store import Store, followed_count, forget_search

from .conftest import CHAT, FakeClock, make_config, make_search
from .test_cycle import cycle, json_of
from .test_hearted_by_item import AD, CHAT_B, Pair


@pytest.fixture
def pair(store: Store, clock: FakeClock) -> Pair:
    return Pair(store, clock)


def parse(**kw: object) -> Config:
    raw = {"searches": [{"name": "rad", "term": "rad"}], **kw}
    return parse_kleinanzeigen(raw, default_chat_id=CHAT, admin_chat_id=None, bot_token="t")


# ---- the setting ---------------------------------------------------------------------
def test_hearted_interval_defaults_to_interval():
    cfg = parse(interval=600)
    assert cfg.hearted_interval is None and cfg.hearted_every == 600
    assert parse().hearted_every == DEFAULT_INTERVAL


def test_hearted_interval_can_be_set_and_cleared():
    assert parse(hearted_interval=120).hearted_every == 120
    assert parse(interval=600, hearted_interval=None).hearted_every == 600


@pytest.mark.parametrize("bad", [59, -1, "60", True, 0])
def test_a_hearted_interval_below_the_minimum_or_not_a_number_is_rejected(bad: object):
    with pytest.raises(ConfigError, match="hearted_interval"):
        parse(hearted_interval=bad)


# ---- the schedule --------------------------------------------------------------------
def scheduled(pair: Pair) -> tuple[RuntimeState, Config]:
    """The pair's searches run every hour, the Hearted listings every two minutes."""
    pair.cfg = replace(pair.cfg, interval=3600.0, hearted_interval=120.0)
    state = RuntimeState()
    cycle(pair.w, pair.clock, pair.store, pair.cfg, state=state)
    return state, pair.cfg


def test_a_hearted_listing_is_rechecked_on_hearted_interval_though_its_search_is_not_due(pair: Pair):
    state, cfg = scheduled(pair)
    pair.heart("rad")
    pair.clock.advance(300)  # the heart is read and the Hearted pass is due; the searches are not
    cycle(pair.w, pair.clock, pair.store, cfg, state=state)
    assert pair.store.is_watched(AD)
    pair.set(title="Neuer Titel")
    pages = len(pair.w.ka_requests)
    pair.clock.advance(300)
    cycle(pair.w, pair.clock, pair.store, cfg, state=state)
    paths = [r.url.path for r in pair.w.ka_requests[pages:]]
    assert not any(p.startswith("/s-") and not p.startswith("/s-anzeige/") for p in paths)  # no scan
    assert "Neuer Titel" in json_of(pair.edits_of("rad")[0])["caption"]


def test_the_hearted_pass_waits_for_its_own_interval(pair: Pair):
    state, cfg = scheduled(pair)
    pair.heart("rad")
    pair.clock.advance(300)
    cycle(pair.w, pair.clock, pair.store, cfg, state=state)
    pair.set(title="Neuer Titel")
    before = pair.fetches()
    pair.clock.advance(10)  # well inside hearted_interval
    cycle(pair.w, pair.clock, pair.store, cfg, state=state)
    assert pair.fetches() == before


def test_a_listing_the_results_page_brought_along_is_not_fetched_twice(pair: Pair):
    pair.heart("rad")
    pair.cycle()
    pair.set(title="Neuer Titel")
    before = pair.fetches()
    pair.cycle()  # the page lists it for two searches, and the Hearted pass is due too
    assert pair.fetches() == before + 1


def test_a_block_backs_the_hearted_pass_off(pair: Pair):
    state, cfg = scheduled(pair)
    pair.heart("rad")
    pair.clock.advance(300)
    cycle(pair.w, pair.clock, pair.store, cfg, state=state)
    pair.w.listing_status[AD] = 429
    pair.clock.advance(300)
    cycle(pair.w, pair.clock, pair.store, cfg, state=state)
    assert state.hearted.failures == 1 and state.hearted.next_due > pair.clock()
    assert state.backing_off()


# ---- the Watch goes away -------------------------------------------------------------
def test_a_hearted_item_of_a_paused_watch_is_still_rechecked_and_its_post_edited(pair: Pair):
    pair.heart("rad")
    pair.cycle()
    pair.set(title="Neuer Titel")
    pair.cfg = make_config(make_search(name="bike", chat_id=CHAT_B))  # "rad" is paused
    pair.cycle()
    [edit] = pair.edits_of("rad")[:1]
    assert "Neuer Titel" in json_of(edit)["caption"]
    assert pair.store.is_watched(AD)


def test_the_hearted_pass_runs_with_no_search_at_all(pair: Pair):
    pair.heart("rad")
    pair.cycle()
    pair.set(title="Neuer Titel")
    pair.cfg = make_config()
    pair.cycle()
    assert "Neuer Titel" in json_of(pair.edits_of("rad")[0])["caption"]


def test_removing_a_watch_keeps_its_hearted_items_followed_and_edited(pair: Pair):
    pair.heart("rad")
    pair.cycle()
    assert followed_count(pair.store._db, "rad") == 1
    forget_search(pair.store._db, "rad", keep_followed=True)
    pair.store._db.commit()
    assert pair.store.is_watched(AD)
    assert pair.store.posts.posts_of_item(SOURCE, AD) == [
        post_key(removed_watch("rad"), AD), post_key("bike", AD)]
    pair.set(title="Neuer Titel")
    pair.cfg = make_config(make_search(name="bike", chat_id=CHAT_B))
    pair.cycle()
    assert "Neuer Titel" in json_of(pair.edits_of("rad")[0])["caption"]


def test_a_hearted_item_of_a_removed_watch_is_never_deleted_for_not_matching(pair: Pair):
    pair.heart("rad")
    pair.cycle()
    forget_search(pair.store._db, "rad", keep_followed=True)
    pair.store._db.commit()
    pair.cfg = make_config()
    pair.set(title="Etwas ganz anderes", desc="Ganz andere Beschreibung")
    pair.cycle()
    assert [r for r in pair.w.sent if r.method == "deleteMessage"] == []
    assert pair.edits_of("rad")


def test_removing_a_watch_without_hearted_items_forgets_everything(pair: Pair):
    pair.cycle()
    assert followed_count(pair.store._db) == 0
    forget_search(pair.store._db, "rad", keep_followed=True)
    pair.store._db.commit()
    assert pair.store.get("rad", AD) is None
    assert pair.store.posts.posts_of_item(SOURCE, AD) == [post_key("bike", AD)]


def test_followed_count_counts_per_watch_and_overall(pair: Pair):
    pair.heart("rad")
    pair.cycle()
    assert followed_count(pair.store._db) == 1
    assert followed_count(pair.store._db, "rad") == 1
    assert followed_count(pair.store._db, "bike") == 1  # bike posted it too
    assert followed_count(pair.store._db, "nope") == 0
