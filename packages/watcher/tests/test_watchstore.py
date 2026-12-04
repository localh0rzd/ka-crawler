from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from watcher.watchstore import WatchStore

KA = {"searches": [{"name": "rad", "term": "rennrad", "radius_km": None}, {"name": "ski", "term": "ski"}]}
MD = {"interval": 90, "watches": [{"name": "tech", "match": {"any": ["sony"]}}]}


def test_a_new_store_is_empty(tmp_path: Path):
    store = WatchStore(tmp_path / "s.db")
    assert store.is_empty()
    assert store.enabled_sections() == {}


def test_imported_sections_come_back_in_the_layout_of_the_config(tmp_path: Path):
    store = WatchStore(tmp_path / "s.db")
    store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    assert not store.is_empty()
    assert store.enabled_sections() == {"kleinanzeigen": KA, "mydealz": MD}  # order of Watches kept
    store.close()
    assert WatchStore(tmp_path / "s.db").enabled_sections() == {"kleinanzeigen": KA, "mydealz": MD}


def test_import_is_refused_when_the_store_already_has_data(tmp_path: Path):
    store = WatchStore(tmp_path / "s.db")
    store.import_sections({"mydealz": MD})
    with pytest.raises(ValueError, match="not empty"):
        store.import_sections({"kleinanzeigen": KA})


def test_a_section_with_only_settings_makes_the_store_non_empty(tmp_path: Path):
    store = WatchStore(tmp_path / "s.db")
    store.import_sections({"mydealz": {"interval": 90}})
    assert not store.is_empty()
    assert store.enabled_sections() == {"mydealz": {"interval": 90, "watches": []}}


def test_import_is_one_transaction(tmp_path: Path):
    store = WatchStore(tmp_path / "s.db")
    bad = {"searches": [{"name": "a"}, {"name": "a"}]}  # duplicate name violates the primary key
    with pytest.raises(sqlite3.IntegrityError):
        store.import_sections({"mydealz": MD, "kleinanzeigen": bad})
    assert store.is_empty()


def test_a_source_can_be_switched_off_and_on(tmp_path: Path):
    store = WatchStore(tmp_path / "s.db")
    store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    store.set_enabled("mydealz", False)
    assert set(store.enabled_sections()) == {"kleinanzeigen"}
    assert store.is_enabled("kleinanzeigen") and not store.is_enabled("mydealz")
    store.set_enabled("mydealz", True)
    assert set(store.enabled_sections()) == {"kleinanzeigen", "mydealz"}


def test_settings_are_replaced_as_a_whole(tmp_path: Path):
    store = WatchStore(tmp_path / "s.db")
    store.import_sections({"mydealz": MD})
    store.set_settings("mydealz", {"recheck_interval": 600})
    assert store.enabled_sections()["mydealz"] == {"recheck_interval": 600, "watches": MD["watches"]}


def test_watches_are_added_replaced_in_place_and_removed(tmp_path: Path):
    store = WatchStore(tmp_path / "s.db")
    store.import_sections({"kleinanzeigen": KA})
    store.upsert_watch("kleinanzeigen", {"name": "neu", "term": "neu"})
    store.upsert_watch("kleinanzeigen", {"name": "rad", "term": "gravel"})  # keeps its place
    names = lambda: [w["name"] for w in store.enabled_sections()["kleinanzeigen"]["searches"]]  # noqa: E731
    assert names() == ["rad", "ski", "neu"]
    assert store.enabled_sections()["kleinanzeigen"]["searches"][0]["term"] == "gravel"
    assert store.remove_watch("kleinanzeigen", "ski") is True
    assert store.remove_watch("kleinanzeigen", "ski") is False
    assert names() == ["rad", "neu"]


def test_upserting_into_a_source_without_settings_creates_it_enabled(tmp_path: Path):
    store = WatchStore(tmp_path / "s.db")
    store.upsert_watch("mydealz", {"name": "tech"})
    assert store.enabled_sections() == {"mydealz": {"watches": [{"name": "tech"}]}}


def test_peek_reads_without_creating_or_changing_anything(tmp_path: Path):
    path = tmp_path / "s.db"
    assert WatchStore.peek(path) is None and not path.exists()
    sqlite3.connect(path).close()  # a database without the tables
    assert WatchStore.peek(path) is None
    store = WatchStore(path)
    assert WatchStore.peek(path) is None  # empty
    store.import_sections({"mydealz": MD})
    assert WatchStore.peek(path) == {"mydealz": MD}


def test_watches_of_a_source_in_order_with_paused_ones_and_empty_when_none(tmp_path: Path):
    store = WatchStore(tmp_path / "s.db")
    assert store.watches("mydealz") == []
    store.import_sections({"kleinanzeigen": KA})
    store.set_paused("kleinanzeigen", "rad", True)
    assert store.watches("kleinanzeigen") == KA["searches"]
    assert store.watches("mydealz") == []
    assert store.watches("kleinanzeigen") == store.all_sections()["kleinanzeigen"]["searches"]
