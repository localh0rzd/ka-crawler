"""/add and /edit against the real Kleinanzeigen Source and a fake site (the `World` of
ka_crawler's tests, which also plays Telegram): the checks go through the Source's client and
back-off, a new Watch seeds silently, a fetch change re-seeds, a filter change does not."""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from ka_crawler.store import Store as _Store

from watcher.adminchat import encode_callback, watch_token
from watcher.settings import parse_source
from watcher.kleinanzeigen import KleinanzeigenSource
from watcher.testing import wait_until
from watcher.watchstore import WatchStore

from .test_live import CONFIG
from .test_orchestrator import ADMIN, Running

_spec = importlib.util.spec_from_file_location(
    "ka_world", Path(__file__).parents[2] / "ka_crawler" / "tests" / "conftest.py")
assert _spec and _spec.loader
ka_world = importlib.util.module_from_spec(_spec)
sys.modules["ka_world"] = ka_world
_spec.loader.exec_module(ka_world)
World, item, listing_id = ka_world.World, ka_world.item, ka_world.listing_id

class Store(_Store):
    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


START = {"searches": [{"name": "rad", "term": "rennrad", "location_id": 4233, "radius_km": 10}]}


def parse(section: Any) -> Any:
    return parse_source(CONFIG, "kleinanzeigen", section)


def fast(seconds: float) -> None:
    time.sleep(min(seconds, 0.001))


@pytest.fixture
def world() -> Any:
    w = World()
    w.set_search(item("no_photos"), item("private_vb"))
    return w


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": START})
    return path


class Real:
    """A running Orchestrator with the real Kleinanzeigen Source over `world`."""

    def __init__(self, world: Any, db: Path) -> None:
        self.world = world
        self.db = db
        self.source = KleinanzeigenSource(
            parse(START), parse=parse, transport=httpx.MockTransport(world._handle))  # noqa: SLF001
        self.running = Running(
            [self.source], world, db, sleep=fast,  # type: ignore[list-item]
            source_builder=lambda name, sec: KleinanzeigenSource(parse(sec), parse=parse))

    def __enter__(self) -> Real:
        self.running.__enter__()
        return self

    def __exit__(self, *exc: object) -> None:
        self.running.__exit__(*exc)

    def say(self, text: str) -> str:
        n = len(admin_texts(self.world))
        self.world.message(ADMIN, text)
        wait_until(lambda: len(admin_texts(self.world)) > n)
        return admin_texts(self.world)[-1]

    def polled(self, name: str) -> bool:
        """The search's first cycle is over: seeded and recorded as polled. Until then the
        cycle may still reset its schedule and failures, so a test that sets them waits for
        this, not for `seeded`."""
        return self.seeded(name) and self.source._state.for_search(name).next_due > 0  # noqa: SLF001

    def seeded(self, name: str) -> bool:
        try:  # a read-only probe: opening a Store here would run its migration beside the app's
            db = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True, timeout=30.0)
        except sqlite3.OperationalError:  # no state file yet
            return False
        try:
            return db.execute("SELECT 1 FROM searches WHERE search_name = ?",
                              (name,)).fetchone() is not None
        except sqlite3.OperationalError:  # the tables are not created yet
            return False
        finally:
            db.close()


def admin_texts(world: Any) -> list[str]:
    return [r.json["text"] for r in world.sent
            if r.method == "sendMessage" and r.json and str(r.chat_id) == str(ADMIN)]


def posts(world: Any) -> list[Any]:
    """What was posted: not the Admin chat's messages, not the button messages after the Posts."""
    return [r for r in world.sent if r.method != "setMyCommands"
            and (r.method != "sendMessage" or (
                str(r.chat_id) != str(ADMIN) and "reply_markup" not in (r.json or {})))]


def stored(db: Path) -> Any:
    with WatchStore(db) as store:
        return store.all_sections()


NEW = "name: bike\nterm: bmx\nlocation: Leipzig\nradius_km: 10\n"


def test_add_resolves_the_location_through_the_sources_client_and_seeds_silently(
    world: Any, db: Path
):
    with Real(world, db) as r:
        wait_until(lambda: r.polled("rad"))
        before = len(world.ka_requests)
        reply = r.say(f"/add kleinanzeigen\n{NEW}")
        assert "Leipzig → 4233 (Leipzig - Sachsen)" in reply and "Added 'bike'" in reply
        assert any(q.url.path == "/s-ort-empfehlungen.json" for q in world.ka_requests[before:])
        wait_until(lambda: r.seeded("bike"))  # the next cycle: seeded without a Post
    assert posts(world) == []
    with Store(db) as s:
        assert s.get("bike", listing_id("no_photos")) is not None
    assert [x["name"] for x in stored(db)["kleinanzeigen"]["searches"]] == ["rad", "bike"]


def test_an_unknown_location_is_refused_and_nothing_is_saved(world: Any, db: Path):
    world.location_json = "{}"
    before = stored(db)
    with Real(world, db) as r:
        reply = r.say(f"/add kleinanzeigen\n{NEW}")
    assert reply.startswith("Not added:") and "'Leipzig' not found" in reply
    assert stored(db) == before


def test_a_category_id_that_is_not_in_the_tree_is_refused(world: Any, db: Path):
    before = stored(db)
    with Real(world, db) as r:
        reply = r.say(f"/add kleinanzeigen\n{NEW}categories:\n  include: [99999999]\n")
        ok = r.say(f"/add kleinanzeigen\n{NEW}categories:\n  include: [217]\n")
    assert reply.startswith("Not added:") and "99999999" in reply
    assert "category ids OK" in ok
    assert [x["name"] for x in stored(db)["kleinanzeigen"]["searches"]] == ["rad", "bike"]
    assert before != stored(db)


def test_a_blocked_site_during_the_lookup_is_refused_with_a_clear_message(world: Any, db: Path):
    world.location_status = 429
    before = stored(db)
    with Real(world, db) as r:
        reply = r.say(f"/add kleinanzeigen\n{NEW}")
    assert "blocked" in reply and reply.startswith("Not added:")
    assert stored(db) == before


def test_a_block_found_by_a_check_puts_the_running_source_into_back_off(world: Any, db: Path):
    world.location_status = 429
    with Real(world, db) as r:
        wait_until(lambda: r.polled("rad"))
        assert "blocked" in r.say(f"/add kleinanzeigen\n{NEW}")
        assert r.source._state.backing_off()  # noqa: SLF001
        assert r.source._state.for_search("rad").failures == 1  # noqa: SLF001
        world.location_status = 200  # the site is fine again, but the Source stays off it
        n = len(world.ka_requests)
        reply = r.say(f"/add kleinanzeigen\n{NEW}")
        assert len(world.ka_requests) == n and "backing off" in reply


def test_a_source_in_back_off_refuses_the_checks_without_asking_the_site(world: Any, db: Path):
    before = stored(db)
    with Real(world, db) as r:
        wait_until(lambda: r.polled("rad"))
        r.source._state.for_search("rad").failures = 1  # noqa: SLF001 - as after a block
        n = len(world.ka_requests)
        reply = r.say(f"/add kleinanzeigen\n{NEW}")
        assert len(world.ka_requests) == n  # the site was not asked
    assert "backing off" in reply and reply.startswith("Not added:")
    assert stored(db) == before


def test_a_location_id_needs_no_lookup(world: Any, db: Path):
    with Real(world, db) as r:
        reply = r.say("/add kleinanzeigen\nname: bike\nterm: bmx\nlocation_id: 4233\nradius_km: 10")
    assert "location id 4233" in reply
    assert not any(q.url.path == "/s-ort-empfehlungen.json" for q in world.ka_requests)


def test_a_fetch_change_reseeds_without_posting_and_keeps_a_hearted_post(world: Any, db: Path):
    with Real(world, db) as r:
        wait_until(lambda: r.polled("rad"))
        ad = listing_id("no_photos")
        with Store(db) as s:  # as if its Post was hearted: the record is notified and watched
            s.save("rad", ad, teaser_hash="h", desc_hash="d", matched=True, notified=True)
            s.set_watched(ad, True)
        world.set_search(item("no_photos"), item("commercial"))  # what is online after the edit
        world.add_listing("commercial")
        reply = r.say("/edit rad\nname: rad\nterm: gravel\nlocation_id: 4233\nradius_km: 10\n")
        assert "seeded again silently" in reply
        wait_until(lambda: any(q.url.query and b"gravel" in q.url.query
                               or "gravel" in q.url.path for q in world.ka_requests))
        time.sleep(0.2)
        wait_until(lambda: r.polled("rad"))
    assert posts(world) == []  # nothing posted for what was online
    with Store(db) as s:
        rec = s.get("rad", ad)
        assert rec is not None and rec.notified and rec.watched
        assert s.get("rad", listing_id("commercial")) is not None


def test_a_filter_change_does_not_judge_the_seen_items_again(world: Any, db: Path):
    with Real(world, db) as r:
        wait_until(lambda: r.polled("rad"))
        n = len(world.listing_requests())
        reply = r.say("/edit rad\nname: rad\nterm: rennrad\nlocation_id: 4233\nradius_km: 10\n"
                      "match:\n  any: [carbon]\n")
        assert "not judged again" in reply
        time.sleep(0.3)
    assert posts(world) == [] and len(world.listing_requests()) == n
    assert stored(db)["kleinanzeigen"]["searches"][0]["match"] == {"any": ["carbon"]}


def test_the_button_posts_the_current_matches_once_through_the_normal_send_path(
    world: Any, db: Path
):
    from watcher.adminchat import encode_callback, watch_token

    ads = [("no_photos", "unbenutzt"), ("private_vb", "unbenutzt")]
    for name, text in ads:
        world.add_listing(name, ka_world.with_description(ka_world.listing_html(name), text))
    with Real(world, db) as r:
        wait_until(lambda: r.polled("rad"))
        r.say("/edit rad\nname: rad\nterm: rennrad\nlocation_id: 4233\nradius_km: 10\n"
              "match:\n  all: [unbenutzt]\n")
        assert posts(world) == []
        data = encode_callback("postnow", "kleinanzeigen", watch_token("rad"))
        world.press(ADMIN, data, query_id="1")
        world.press(ADMIN, data, query_id="2")  # twice
        wait_until(lambda: len([p for p in posts(world) if p.method == "sendMessage"]) == 2)
        time.sleep(0.3)
        world.press(ADMIN, data, query_id="3")  # and again later
        wait_until(lambda: len(world.sent and [q for q in world.sent
                                               if q.method == "answerCallbackQuery"]) == 3)
        time.sleep(0.3)
    assert len([p for p in posts(world) if p.method == "sendMessage"]) == 2


def test_the_button_shows_its_progress_in_one_status_message(world: Any, db: Path):
    from watcher.adminchat import encode_callback, watch_token

    for name in ("no_photos", "private_vb"):
        world.add_listing(name, ka_world.with_description(ka_world.listing_html(name), "unbenutzt"))
    with Real(world, db) as r:
        wait_until(lambda: r.polled("rad"))
        r.say("/edit rad\nname: rad\nterm: rennrad\nlocation_id: 4233\nradius_km: 10\n"
              "match:\n  all: [unbenutzt]\n")
        world.press(ADMIN, encode_callback("postnow", "kleinanzeigen", watch_token("rad")))
        wait_until(lambda: any("done" in (q.json or {}).get("text", "") for q in _edits(world)))
    [queued] = [q for q in _menu_texts(world) if "waiting for the next cycle" in q.json["text"]]
    edits = _edits(world)
    assert {q.json["message_id"] for q in edits} == {queued.result_id}  # one message, edited
    assert edits[-1].json["text"] == "✅ 'rad': done — 2 checked, 2 posted."
    assert any("checking listings" in q.json["text"] for q in edits)


def _edits(world: Any) -> list[Any]:
    return [r for r in world.sent if r.method == "editMessageText" and str(r.chat_id) == str(ADMIN)]


def test_a_check_for_a_watch_that_is_not_in_the_section_says_watch_not_search(
    world: Any, db: Path
):
    from watchconfig import ConfigError

    with Real(world, db) as r:
        with pytest.raises(ConfigError, match="Watch 'nope' is not in the section"):
            r.source.check_watch({"searches": [{"name": "x", "term": "y"}]}, "nope", fast)


def _menu_texts(world: Any) -> list[Any]:
    return [r for r in world.sent if r.method == "sendMessage" and str(r.chat_id) == str(ADMIN)]


def _ask_city(world: Any, city: str) -> None:
    """Press [Location] on the card of 'rad' and answer the prompt with `city`."""
    world.press(ADMIN, encode_callback("m", "lc", "kleinanzeigen", watch_token("rad")))
    wait_until(lambda: len(_menu_texts(world)) == 1)
    world.message(ADMIN, city, reply_to=_menu_texts(world)[0].result_id)
    wait_until(lambda: len(_menu_texts(world)) == 2)


def test_the_menu_offers_the_places_the_sources_client_found(world: Any, db: Path):
    with Real(world, db) as r:
        wait_until(lambda: r.polled("rad"))
        _ask_city(world, "Leipzig")
    offered = [b["text"] for row in _menu_texts(world)[1].json["reply_markup"]["inline_keyboard"]
               for b in row]
    assert offered[:3] == ["Leipzig - Sachsen", "Leipzig, Zentrum - Leipzig",
                           "Leipzig, Zentrum-Nord - Leipzig"]
    assert len(offered) == 8 + 2  # at most 8 places, then [Type again] and [Cancel]
    assert any(q.url.path == "/s-ort-empfehlungen.json" for q in world.ka_requests)


def test_a_blocked_menu_lookup_puts_the_source_into_back_off_and_saves_nothing(world: Any, db: Path):
    world.location_status = 429
    before = stored(db)
    with Real(world, db) as r:
        wait_until(lambda: r.polled("rad"))
        _ask_city(world, "Leipzig")
        assert "blocked" in _menu_texts(world)[1].json["text"]
        assert r.source._state.backing_off()  # noqa: SLF001
    assert stored(db) == before
