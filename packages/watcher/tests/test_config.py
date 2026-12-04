from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from watcher.config import TOKEN_ENV, ConfigError, load_config, parse_config

ENV = {TOKEN_ENV: "123:TOKEN"}
KA = {"searches": [{"name": "rad", "term": "rennrad", "location": "Leipzig", "radius_km": 20}]}


def cfg(**sections: Any) -> dict[str, Any]:
    return {"telegram": {"default_chat_id": 1, "admin_chat_id": 2}, **sections}


def test_the_telegram_settings_are_parsed_and_the_source_sections_kept_raw():
    c = parse_config(cfg(kleinanzeigen=KA), ENV)
    assert c.bot_token == "123:TOKEN" and c.admin_chat_id == 2 and c.default_chat_id == 1
    assert c.sections == {"kleinanzeigen": KA}  # validated only when imported (load_sources)


def test_a_missing_telegram_section_is_an_error():
    with pytest.raises(ConfigError, match="telegram: section is missing"):
        parse_config({"kleinanzeigen": KA}, ENV)


def test_no_source_section_is_needed():
    assert parse_config(cfg(), ENV).sections == {}


def test_the_old_ka_layout_is_rejected_with_the_new_layout_shown():
    old = {"telegram": {"default_chat_id": 1}, **KA}
    with pytest.raises(ConfigError) as err:
        parse_config(old, ENV)
    msg = str(err.value)
    assert "old Kleinanzeigen layout" in msg
    assert "kleinanzeigen:\n  searches:" in msg


def test_unknown_keys_are_rejected():
    with pytest.raises(ConfigError, match="unknown key.*mydeals"):
        parse_config(cfg(kleinanzeigen=KA, mydeals={}), ENV)
    with pytest.raises(ConfigError, match=r"telegram: unknown key.*token"):
        parse_config({"telegram": {"token": "x"}, "kleinanzeigen": KA}, ENV)


def test_the_token_comes_from_the_environment_and_is_optional_for_a_dry_run():
    with pytest.raises(ConfigError, match=TOKEN_ENV):
        parse_config(cfg(kleinanzeigen=KA), {})
    assert parse_config(cfg(kleinanzeigen=KA), {}, require_token=False).bot_token is None


def test_load_config_reports_unreadable_and_invalid_files(tmp_path: Path):
    with pytest.raises(ConfigError, match="cannot read config file"):
        load_config(tmp_path / "missing.yaml", ENV)
    bad = tmp_path / "bad.yaml"
    bad.write_text("telegram: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_config(bad, ENV)
    ok = tmp_path / "ok.yaml"
    ok.write_text(yaml.safe_dump(cfg(kleinanzeigen=KA)), encoding="utf-8")
    assert load_config(ok, ENV).sections == {"kleinanzeigen": KA}


MD = {"interval": 90, "watches": [{"name": "tech", "match": {"any": ["Sony"]}, "backfill": True}]}


def test_both_sections_are_kept():
    assert set(parse_config(cfg(kleinanzeigen=KA, mydealz=MD), ENV).sections) == {
        "kleinanzeigen", "mydealz"}


def test_a_section_must_be_a_mapping():
    with pytest.raises(ConfigError, match="kleinanzeigen: expected a mapping"):
        parse_config(cfg(kleinanzeigen=[1]), ENV)


# ---- load_sources: one-time import of the YAML sections into the database --------------------

import logging  # noqa: E402

from watcher.config import import_pending, load_sources as _load_sources  # noqa: E402
from watcher.watchstore import WatchStore  # noqa: E402


def load_sources(config, db: Path, *, read_only: bool = False):
    """A start: read, then (as the Orchestrator does after the Telegram check) import."""
    configs = _load_sources(config, db, read_only=read_only)
    import_pending(configs, db)
    return configs


def sources_config(**sections: Any):
    return parse_config(cfg(**sections), ENV)


def test_the_first_start_validates_and_imports_the_yaml_sections(tmp_path: Path):
    db = tmp_path / "s.db"
    s = load_sources(sources_config(kleinanzeigen=KA, mydealz=MD), db)
    assert s.kleinanzeigen is not None and s.mydealz is not None
    assert [x.name for x in s.kleinanzeigen.searches] == ["rad"]
    assert s.kleinanzeigen.searches[0].chat_id == 1  # falls back to telegram.default_chat_id
    assert s.kleinanzeigen.admin_chat_id == 2 and s.kleinanzeigen.bot_token == "123:TOKEN"
    assert s.mydealz.interval == 90.0 and s.mydealz.admin_chat_id == 2
    assert s.ignored_yaml == ()
    assert WatchStore(db).enabled_sections() == {"kleinanzeigen": KA, "mydealz": MD}


def test_loading_alone_never_creates_the_state_file(tmp_path: Path):
    db = tmp_path / "s.db"
    configs = _load_sources(sources_config(kleinanzeigen=KA), db)
    assert configs.kleinanzeigen is not None and configs.pending_import == {"kleinanzeigen": KA}
    assert not db.exists()
    import_pending(configs, db)
    assert WatchStore(db).enabled_sections() == {"kleinanzeigen": KA}


def test_later_starts_read_the_database_and_ignore_the_yaml_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    db = tmp_path / "s.db"
    load_sources(sources_config(kleinanzeigen=KA), db)
    store = WatchStore(db)
    store.upsert_watch("kleinanzeigen", {"name": "neu", "term": "ski", "location": "Leipzig", "radius_km": 5})
    store.close()
    with caplog.at_level(logging.WARNING, logger="watcher.config"):
        s = load_sources(sources_config(kleinanzeigen=KA, mydealz=MD), db)
    assert s.kleinanzeigen is not None and s.mydealz is None
    assert [x.name for x in s.kleinanzeigen.searches] == ["rad", "neu"]
    assert s.ignored_yaml == ("kleinanzeigen", "mydealz")
    assert "kleinanzeigen, mydealz" in caplog.text and "ignored" in caplog.text


def test_no_warning_when_the_yaml_has_no_source_sections(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    db = tmp_path / "s.db"
    load_sources(sources_config(kleinanzeigen=KA), db)
    with caplog.at_level(logging.WARNING, logger="watcher.config"):
        s = load_sources(sources_config(), db)
    assert s.kleinanzeigen is not None and s.ignored_yaml == () and not caplog.records


def test_an_invalid_section_on_the_first_start_is_a_config_error_and_imports_nothing(tmp_path: Path):
    db = tmp_path / "s.db"
    with pytest.raises(ConfigError, match="at least one search"):
        load_sources(sources_config(mydealz=MD, kleinanzeigen={"searches": []}), db)
    with pytest.raises(ConfigError, match="rad"):
        load_sources(sources_config(kleinanzeigen={"searches": [{"name": "rad"}]}), db)
    with pytest.raises(ConfigError, match="kleinanzeigen"):
        load_sources(sources_config(kleinanzeigen={**KA, "interval": 5}), db)
    with pytest.raises(ConfigError, match="mydealz.watches"):
        load_sources(sources_config(mydealz={"interval": 120}), db)
    assert WatchStore(db).is_empty()


def test_an_invalid_yaml_section_is_not_looked_at_once_the_database_has_data(tmp_path: Path):
    db = tmp_path / "s.db"
    load_sources(sources_config(kleinanzeigen=KA), db)
    s = load_sources(sources_config(mydealz={"interval": 1}), db)  # would be an error on import
    assert s.mydealz is None and s.ignored_yaml == ("mydealz",)


def test_a_start_without_any_source_is_fine_and_imports_nothing(tmp_path: Path):
    s = load_sources(sources_config(), tmp_path / "s.db")
    assert s.kleinanzeigen is None and s.mydealz is None
    assert WatchStore(tmp_path / "s.db").is_empty()  # a later start still imports the YAML


def test_a_disabled_source_or_one_without_watches_is_not_configured(tmp_path: Path):
    db = tmp_path / "s.db"
    load_sources(sources_config(kleinanzeigen=KA, mydealz=MD), db)
    store = WatchStore(db)
    store.set_enabled("kleinanzeigen", False)
    store.remove_watch("mydealz", "tech")
    store.close()
    s = load_sources(sources_config(), db)
    assert s.kleinanzeigen is None and s.mydealz is None


def test_stored_settings_are_applied_and_validated_by_the_same_parser(tmp_path: Path):
    db = tmp_path / "s.db"
    load_sources(sources_config(mydealz=MD), db)
    store = WatchStore(db)
    store.set_settings("mydealz", {"interval": 45, "recheck_interval": 600})
    store.close()
    s = load_sources(sources_config(), db)
    assert s.mydealz is not None and (s.mydealz.interval, s.mydealz.recheck_interval) == (45, 600)
    store = WatchStore(db)
    store.set_settings("mydealz", {"interval": 1})
    store.close()
    with pytest.raises(ConfigError, match="mydealz.interval"):
        load_sources(sources_config(), db)


def test_read_only_uses_the_database_when_it_has_data_and_writes_nothing(tmp_path: Path):
    db = tmp_path / "s.db"
    load_sources(sources_config(kleinanzeigen=KA), db)
    before = db.read_bytes()
    s = load_sources(sources_config(mydealz=MD), db, read_only=True)
    assert s.kleinanzeigen is not None and s.mydealz is None
    assert s.ignored_yaml == ("mydealz",)
    assert db.read_bytes() == before


def test_read_only_falls_back_to_the_yaml_without_a_database_or_with_an_empty_one(tmp_path: Path):
    db = tmp_path / "s.db"
    s = load_sources(sources_config(kleinanzeigen=KA), db, read_only=True)
    assert s.kleinanzeigen is not None and not db.exists()  # nothing created
    WatchStore(db).close()
    s = load_sources(sources_config(mydealz=MD), db, read_only=True)
    assert s.mydealz is not None and WatchStore(db).is_empty()  # nothing imported
    with pytest.raises(ConfigError, match="at least one search"):
        load_sources(sources_config(kleinanzeigen={"searches": []}), db, read_only=True)
