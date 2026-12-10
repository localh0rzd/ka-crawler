"""Toggles and choice buttons of the Menu (spec decision 10): on/off fields flip and save in one
press; the mydealz types are a multi-select that never ends up empty."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from watchconfig import ConfigError
from tgpost.testing import FakeTelegram, TgRequest

from watcher.adminchat import watch_token
from watcher.menu import menu_button
from watcher.source import Reseed
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import by_method
from .test_live import Sources
from .test_menu import KA, MD, card, data_of, edits, labels, seed
from .test_orchestrator import ADMIN, Running

CARD_ID = 8000


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    return path


def stored(db: Path, source: str, name: str) -> dict[str, Any]:
    with WatchStore(db) as store:
        return next(w for w in store.watches(source) if w["name"] == name)


def running(tg: FakeTelegram, db: Path, *live: FakeSource) -> Running:
    return Running(list(live), tg, db, source_builder=Sources())


def open_card(tg: FakeTelegram, source: str, name: str) -> TgRequest:
    tg.press(ADMIN, menu_button(*card(source, name)), query_id="c", message_id=CARD_ID)
    wait_until(lambda: len(edits(tg)) == 1)
    return edits(tg)[-1]


def press_button(tg: FakeTelegram, shown: TgRequest, label: str, query: str = "p") -> TgRequest:
    count = len(edits(tg))
    tg.press(ADMIN, data_of(shown, label), query_id=query + str(count), message_id=CARD_ID)
    wait_until(lambda: len(edits(tg)) == count + 1)
    return edits(tg)[-1]


@pytest.mark.parametrize(("source", "name", "label", "key", "before"), [
    ("kleinanzeigen", "Rennrad", "Private only", "private_only", True),
    ("kleinanzeigen", "bare", "Price required", "price_required", False),
    ("kleinanzeigen", "bare", "Backfill", "backfill", False),
    ("mydealz", "tv", "Free only", "free_only", False),
    ("mydealz", "Kaffee", "Exclude local", "exclude_local", False),
    ("mydealz", "Kaffee", "Backfill", "backfill", False),
])
def test_a_toggle_flips_the_stored_value_and_the_card(
    tg: FakeTelegram, db: Path, source: str, name: str, label: str, key: str, before: bool
):
    with running(tg, db):
        shown = open_card(tg, source, name)
        assert f"{'✅' if before else '⬜'} {label}" in labels(shown)
        flipped = press_button(tg, shown, f"{'✅' if before else '⬜'} {label}")
        assert f"{'⬜' if before else '✅'} {label}" in labels(flipped)
        back = press_button(tg, flipped, f"{'⬜' if before else '✅'} {label}")
    assert stored(db, source, name).get(key, False) is before
    assert flipped.text.startswith(f"{label} changed.")
    assert f"{'⬜' if before else '✅'} {label}" not in labels(back)


def test_a_toggle_edits_in_place_and_stored_value_is_flipped(tg: FakeTelegram, db: Path):
    with running(tg, db):
        shown = open_card(tg, "mydealz", "tv")
        press_button(tg, shown, "⬜ Free only")
    assert stored(db, "mydealz", "tv")["free_only"] is True
    assert not by_method(tg, "sendMessage")


def test_switching_a_toggle_off_removes_its_key_instead_of_storing_false(
    tg: FakeTelegram, db: Path
):
    with running(tg, db):
        shown = open_card(tg, "kleinanzeigen", "Rennrad")
        press_button(tg, shown, "✅ Private only")
    assert "private_only" not in stored(db, "kleinanzeigen", "Rennrad")


def test_a_toggle_on_a_paused_watch_keeps_it_paused(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.set_paused("kleinanzeigen", "bare", True)
    seed(db, "kleinanzeigen", "bare")
    with running(tg, db):
        shown = open_card(tg, "kleinanzeigen", "bare")
        flipped = press_button(tg, shown, "⬜ Private only")
    with WatchStore(db) as store:
        assert "bare" in store.paused_names("kleinanzeigen")
    assert "paused" in flipped.text and "Resume" in labels(flipped)


def test_a_toggle_is_not_a_fetch_key_so_nothing_is_reseeded(tg: FakeTelegram, db: Path):
    src = FakeSource("kleinanzeigen")
    with running(tg, db, src):
        shown = open_card(tg, "kleinanzeigen", "bare")
        press_button(tg, shown, "⬜ Private only")
        wait_until(lambda: bool(src.applied))
    assert Reseed("bare") not in src.applied[-1][1]


# ---- the Shipping cycle button ------------------------------------------------------------------
def test_the_shipping_button_cycles_any_shippable_pickup_only_any(tg: FakeTelegram, db: Path):
    with running(tg, db):
        shown = open_card(tg, "kleinanzeigen", "Rennrad")
        assert "Shipping: any" in labels(shown) and "✅ Private only" in labels(shown)
        assert "Shipping: any (default)" in shown.text
        shippable = press_button(tg, shown, "Shipping: any")
        assert stored(db, "kleinanzeigen", "Rennrad")["shipping"] == "shippable"
        pickup = press_button(tg, shippable, "Shipping: shippable")
        assert stored(db, "kleinanzeigen", "Rennrad")["shipping"] == "pickup_only"
        back = press_button(tg, pickup, "Shipping: pickup only")
    assert "shipping" not in stored(db, "kleinanzeigen", "Rennrad")  # any: the key is removed
    assert "Shipping: any" in labels(back)
    assert "Shipping: shippable" in shippable.text and shippable.text.startswith("Shipping")
    assert "Shipping: pickup_only" in pickup.text
    assert "Shipping: any (default)" in back.text
    assert not by_method(tg, "sendMessage")  # edited in place


def test_the_filter_toggles_share_a_row_and_shipping_and_ad_type_the_next(tg: FakeTelegram, db: Path):
    with running(tg, db):
        shown = open_card(tg, "kleinanzeigen", "bare")
    assert shown.json is not None
    rows = [[b["text"] for b in row] for row in shown.json["reply_markup"]["inline_keyboard"]]
    assert ["⬜ Private only", "⬜ Price required"] in rows
    assert ["Shipping: any", "Ad type: any"] in rows


# ---- the Ad type cycle button -------------------------------------------------------------------
def test_the_ad_type_button_cycles_any_offer_seek_any(tg: FakeTelegram, db: Path):
    with running(tg, db):
        shown = open_card(tg, "kleinanzeigen", "Rennrad")
        assert "Ad type: any" in labels(shown) and "Ad type: any (default)" in shown.text
        offer = press_button(tg, shown, "Ad type: any")
        assert stored(db, "kleinanzeigen", "Rennrad")["ad_type"] == "offer"
        seek = press_button(tg, offer, "Ad type: offer")
        assert stored(db, "kleinanzeigen", "Rennrad")["ad_type"] == "seek"
        back = press_button(tg, seek, "Ad type: seek")
    assert "ad_type" not in stored(db, "kleinanzeigen", "Rennrad")  # any: the key is removed
    assert "Ad type: any" in labels(back) and "Ad type: any (default)" in back.text


def test_the_ad_type_is_a_fetch_key_so_the_watch_is_reseeded(tg: FakeTelegram, db: Path):
    seed(db, "kleinanzeigen", "bare")
    src = FakeSource("kleinanzeigen")
    with running(tg, db, src):
        shown = open_card(tg, "kleinanzeigen", "bare")
        press_button(tg, shown, "Ad type: any")
        wait_until(lambda: bool(src.applied))
    assert Reseed("bare") in src.applied[-1][1]


def test_mydealz_has_no_ad_type_button(tg: FakeTelegram, db: Path):
    with running(tg, db):
        shown = open_card(tg, "mydealz", "tv")
    assert not any(label.startswith("Ad type") for label in labels(shown))


def test_mydealz_has_no_shipping_button(tg: FakeTelegram, db: Path):
    with running(tg, db):
        shown = open_card(tg, "mydealz", "tv")
    assert not any(label.startswith("Shipping") for label in labels(shown))


def test_the_shipping_button_on_a_paused_watch_keeps_it_paused(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.set_paused("kleinanzeigen", "bare", True)
    seed(db, "kleinanzeigen", "bare")
    with running(tg, db):
        shown = open_card(tg, "kleinanzeigen", "bare")
        changed = press_button(tg, shown, "Shipping: any")
    with WatchStore(db) as store:
        assert "bare" in store.paused_names("kleinanzeigen")
    assert "paused" in changed.text and "Resume" in labels(changed)


def test_shipping_is_a_filter_so_nothing_is_reseeded(tg: FakeTelegram, db: Path):
    src = FakeSource("kleinanzeigen")
    with running(tg, db, src):
        shown = open_card(tg, "kleinanzeigen", "bare")
        press_button(tg, shown, "Shipping: any")
        wait_until(lambda: bool(src.applied))
    assert Reseed("bare") not in src.applied[-1][1]


def test_the_shipping_button_of_a_removed_watch_says_it_no_longer_exists(
    tg: FakeTelegram, db: Path
):
    with running(tg, db):
        shown = open_card(tg, "kleinanzeigen", "bare")
        with WatchStore(db) as store:
            store.remove_watch("kleinanzeigen", "bare")
        stale = press_button(tg, shown, "Shipping: any")
    assert stale.text == "This Watch no longer exists."


def types_screen(tg: FakeTelegram, name: str = "Kaffee") -> TgRequest:
    return press_button(tg, open_card(tg, "mydealz", name), "Types ▸")


def test_the_types_screen_shows_the_default_as_ticked(tg: FakeTelegram, db: Path):
    with running(tg, db):
        screen = types_screen(tg)
    assert labels(screen)[:3] == ["✅ Deal", "✅ Voucher", "⬜ Discussion"]
    assert "Default" in labels(screen) and "⬅ Back" in labels(screen)


def test_types_toggle_stores_the_selection_in_order_and_stays_on_the_screen(
    tg: FakeTelegram, db: Path
):
    with running(tg, db):
        screen = types_screen(tg)
        screen = press_button(tg, screen, "⬜ Discussion")
        assert labels(screen)[:3] == ["✅ Deal", "✅ Voucher", "✅ Discussion"]
        screen = press_button(tg, screen, "✅ Deal")
        assert labels(screen)[:3] == ["⬜ Deal", "✅ Voucher", "✅ Discussion"]
        assert screen.text.startswith("Types changed.")
        back = press_button(tg, screen, "⬅ Back")
    assert stored(db, "mydealz", "Kaffee")["types"] == ["voucher", "discussion"]
    assert "Types: voucher, discussion" in back.text


def test_unticking_the_last_type_is_refused_with_a_toast(tg: FakeTelegram, db: Path):
    with running(tg, db):
        screen = types_screen(tg, "tv")  # types: [deal]
        tg.press(ADMIN, data_of(screen, "✅ Deal"), query_id="last", message_id=CARD_ID)
        wait_until(lambda: any(
            r.json and r.json.get("callback_query_id") == "last" and r.json.get("text")
            for r in by_method(tg, "answerCallbackQuery")))
    toast = [r.json for r in by_method(tg, "answerCallbackQuery")
             if r.json and r.json.get("callback_query_id") == "last"][0]
    assert toast and "last" in toast["text"]
    assert stored(db, "mydealz", "tv")["types"] == ["deal"]
    assert len(edits(tg)) == 2  # the card and the types screen; no redraw


def test_default_clears_the_types_key(tg: FakeTelegram, db: Path):
    with running(tg, db):
        screen = types_screen(tg, "tv")
        after = press_button(tg, screen, "Default")
    assert "types" not in stored(db, "mydealz", "tv")
    assert labels(after)[:3] == ["✅ Deal", "✅ Voucher", "⬜ Discussion"]


def test_types_on_a_paused_watch_stays_paused(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.set_paused("mydealz", "Kaffee", True)
    with running(tg, db):
        screen = press_button(tg, types_screen(tg), "⬜ Discussion")
    with WatchStore(db) as store:
        assert "Kaffee" in store.paused_names("mydealz")
    assert "paused" in screen.text


def test_the_kleinanzeigen_card_has_no_types_button(tg: FakeTelegram, db: Path):
    with running(tg, db):
        shown = open_card(tg, "kleinanzeigen", "bare")
    assert "Types ▸" not in labels(shown)
    assert watch_token("bare")


@pytest.mark.parametrize(("source", "name", "path"), [
    ("kleinanzeigen", "Rennrad", ["✅ Private only"]),             # a toggle
    ("kleinanzeigen", "Rennrad", ["Radius", "50 km"]),                # a radius button
    ("mydealz", "tv", ["Types ▸", "⬜ Voucher"]),                  # a multi-select
    ("mydealz", "tv", ["Types ▸", "Default"]),                     # its Default
])
def test_a_refusal_of_the_source_check_is_a_toast_and_saves_nothing(
    tg: FakeTelegram, db: Path, source: str, name: str, path: list[str]
):
    src = FakeSource(source)
    before = stored(db, source, name)
    with running(tg, db, src):
        shown = open_card(tg, source, name)
        for label in path[:-1]:
            shown = press_button(tg, shown, label)
        src.check_error = ConfigError("Kleinanzeigen is backing off; try again later")
        count = len(edits(tg))
        tg.press(ADMIN, data_of(shown, path[-1]), query_id="boom", message_id=CARD_ID)
        wait_until(lambda: any(
            (r.json or {}).get("callback_query_id") == "boom"
            for r in by_method(tg, "answerCallbackQuery")))
    [toast] = [r for r in by_method(tg, "answerCallbackQuery")
               if (r.json or {}).get("callback_query_id") == "boom"]
    assert toast.json and toast.json["text"] == "Kleinanzeigen is backing off; try again later"
    assert len(edits(tg)) == count and stored(db, source, name) == before
    assert not by_method(tg, "sendMessage")
