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


def test_a_kleinanzeigen_section_is_parsed_with_the_shared_telegram_settings():
    c = parse_config(cfg(kleinanzeigen=KA), ENV)
    assert c.bot_token == "123:TOKEN" and c.admin_chat_id == 2 and c.default_chat_id == 1
    assert c.kleinanzeigen is not None
    assert [s.name for s in c.kleinanzeigen.searches] == ["rad"]
    assert c.kleinanzeigen.searches[0].chat_id == 1  # falls back to telegram.default_chat_id


def test_a_missing_telegram_section_is_an_error():
    with pytest.raises(ConfigError, match="telegram: section is missing"):
        parse_config({"kleinanzeigen": KA}, ENV)


def test_at_least_one_source_section_is_required():
    with pytest.raises(ConfigError, match="no Source is configured"):
        parse_config(cfg(), ENV)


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
    with pytest.raises(ConfigError, match="kleinanzeigen"):
        parse_config(cfg(kleinanzeigen={**KA, "interval": 5}), ENV)


def test_ka_validation_is_reused_for_the_kleinanzeigen_section():
    with pytest.raises(ConfigError, match="at least one search"):
        parse_config(cfg(kleinanzeigen={"searches": []}), ENV)
    with pytest.raises(ConfigError, match="rad"):
        parse_config(cfg(kleinanzeigen={"searches": [{"name": "rad"}]}), ENV)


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
    assert load_config(ok, ENV).kleinanzeigen is not None


MD = {"interval": 90, "watches": [{"name": "tech", "match": {"any": ["Sony"]}, "backfill": True}]}


def test_a_mydealz_section_is_parsed_and_alone_is_enough():
    c = parse_config(cfg(mydealz=MD), ENV)
    assert c.kleinanzeigen is None and c.mydealz is not None
    assert c.mydealz.interval == 90.0 and c.mydealz.admin_chat_id == 2  # warnings go to the admin
    [w] = c.mydealz.watches
    assert (w.name, w.chat_id, w.backfill) == ("tech", 1, True)  # chat: telegram.default_chat_id


def test_both_sources_can_be_configured_together():
    c = parse_config(cfg(kleinanzeigen=KA, mydealz=MD), ENV)
    assert c.kleinanzeigen is not None and c.mydealz is not None


def test_a_mydealz_error_is_a_configuration_error():
    with pytest.raises(ConfigError, match="mydealz.watches"):
        parse_config(cfg(mydealz={"interval": 120}), ENV)
