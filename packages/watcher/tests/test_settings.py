from __future__ import annotations

from pathlib import Path

import pytest
from watchconfig import ConfigError

from watcher.settings import TOKEN_ENV, Settings, load_sources, read_settings, with_stored_chats
from watcher.watchstore import WatchStore

ENV = {TOKEN_ENV: "1:T"}
KA = {"searches": [{"name": "rad", "term": "rennrad"}]}
MD = {"interval": 90, "watches": [{"name": "tech", "match": {"any": ["sony"]}}]}


def test_the_token_comes_from_the_environment(tmp_path: Path):
    assert read_settings(ENV, tmp_path / "s.db").bot_token == "1:T"
    with pytest.raises(ConfigError, match=TOKEN_ENV):
        read_settings({}, tmp_path / "s.db")
    assert read_settings({}, tmp_path / "s.db", require_token=False).bot_token is None


def test_the_chats_come_from_the_database_and_nothing_is_created(tmp_path: Path):
    db = tmp_path / "s.db"
    s = read_settings(ENV, db)
    assert (s.admin_chat_id, s.default_chat_id) == (None, None) and not db.exists()
    with WatchStore(db) as store:
        store.set_chat_setting("admin_chat_id", 2)
        store.set_chat_setting("default_chat_id", "@news")
    s = read_settings(ENV, db)
    assert (s.admin_chat_id, s.default_chat_id) == (2, "@news")


def test_a_stored_chat_that_is_not_valid_is_a_configuration_error(tmp_path: Path):
    db = tmp_path / "s.db"
    with WatchStore(db) as store:
        store.set_chat_setting("admin_chat_id", "")
    with pytest.raises(ConfigError, match="admin_chat_id"):
        read_settings(ENV, db)


def test_with_stored_chats_sees_a_chat_claimed_later_and_keeps_one_it_lacks(tmp_path: Path):
    db = tmp_path / "s.db"
    base = Settings("1:T", admin_chat_id=1, default_chat_id=9)
    assert with_stored_chats(base, db) == base
    with WatchStore(db) as store:
        store.set_chat_setting("admin_chat_id", 4)
    assert with_stored_chats(base, db) == Settings("1:T", admin_chat_id=4, default_chat_id=9)


def test_load_sources_reads_the_enabled_sections_without_writing(tmp_path: Path):
    db = tmp_path / "s.db"
    settings = Settings("1:T", default_chat_id=1)
    assert load_sources(settings, db).kleinanzeigen is None and not db.exists()
    with WatchStore(db) as store:
        store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
        store.set_enabled("mydealz", False)
    before = db.read_bytes()
    s = load_sources(settings, db)
    assert s.kleinanzeigen is not None and [x.name for x in s.kleinanzeigen.searches] == ["rad"]
    assert s.mydealz is None  # off
    assert db.read_bytes() == before


def test_a_source_without_watches_is_none(tmp_path: Path):
    db = tmp_path / "s.db"
    with WatchStore(db) as store:
        store.import_sections({"mydealz": {"interval": 120}})
    assert load_sources(Settings("1:T", default_chat_id=1), db).mydealz is None


def test_an_invalid_stored_section_is_a_configuration_error(tmp_path: Path):
    db = tmp_path / "s.db"
    with WatchStore(db) as store:
        store.import_sections({"mydealz": {"interval": 1, "watches": [{"name": "w"}]}})
    with pytest.raises(ConfigError, match="interval"):
        load_sources(Settings("1:T", default_chat_id=1), db)
