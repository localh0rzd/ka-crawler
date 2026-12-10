from __future__ import annotations

import logging

import httpx
import pytest

from ka_crawler.client import KaClient
from ka_crawler.config import Config, parse_kleinanzeigen
from watchconfig import ConfigError
from ka_crawler.location import resolve_locations

from .conftest import World, parse_config, parse_text

ENV = {"TELEGRAM_BOT_TOKEN": "t"}


FULL = """
telegram:
  default_chat_id: 123
  admin_chat_id: 456
searches:
  - name: rennrad-leipzig
    term: rennrad
    location: Leipzig
    radius_km: 10
    private_only: true
    price_required: true
    backfill: true
    match:
      all: [unbenutzt]
      any: [OVP, originalverpackt]
      none: [defekt]
      regex: '\\b(52|54) ?cm\\b'
      price: {min: 50, max: 300}
  - name: second
    term: gravel
    location_id: 4233
    radius_km: 50
    chat_id: 789
"""


def test_a_full_section_parses():
    cfg = parse_text(FULL, ENV)
    assert cfg.bot_token == "t" and cfg.admin_chat_id == 456
    first, second = cfg.searches
    assert first.chat_id == 123 and second.chat_id == 789
    assert first.private_only and first.backfill and not second.backfill
    assert first.price_required and not second.price_required
    assert first.match.all == ("unbenutzt",) and first.match.any == ("OVP", "originalverpackt")
    assert first.match.regex is not None and first.match.regex.search("54 CM")
    assert first.match.price is not None and first.match.price.max == 300
    assert second.location_id == 4233 and second.location is None


def test_shipping_defaults_to_any_and_accepts_the_three_values():
    assert parse_text(BASE, ENV).searches[0].shipping == "any"
    for value in ("any", "shippable", "pickup_only"):
        cfg = parse_text(BASE + f"    shipping: {value}\n", ENV)
        assert cfg.searches[0].shipping == value


@pytest.mark.parametrize("value", ["pickup", "true", "''", "1", "Shippable"])
def test_invalid_shipping_names_the_allowed_values(value: str):
    msg = bad(BASE + f"    shipping: {value}\n")
    assert "shipping" in msg and "any, shippable, pickup_only" in msg and "'x'" in msg


def bad(text: str, env=ENV) -> str:
    with pytest.raises(ConfigError) as exc:
        parse_text(text, env)
    return str(exc.value)


BASE = "telegram: {default_chat_id: 1}\nsearches:\n  - name: x\n    term: a\n    location: Leipzig\n    radius_km: 10\n"


def test_minimal_config_is_valid():
    assert len(parse_text(BASE, ENV).searches) == 1


@pytest.mark.parametrize("radius", [7, 0, 250, "10", 10.5])
def test_invalid_radius(radius):
    msg = bad(BASE.replace("radius_km: 10", f"radius_km: {radius!r}"))
    assert "radius_km" in msg and "5/10/20/30/50/100/150/200" in msg and "'x'" in msg


@pytest.mark.parametrize("radius", [5, 10, 20, 30, 50, 100, 150, 200])
def test_valid_radii(radius: int):
    cfg = parse_text(BASE.replace("radius_km: 10", f"radius_km: {radius}"), ENV)
    assert cfg.searches[0].radius_km == radius


def test_invalid_regex():
    msg = bad(BASE + "    match:\n      regex: '('\n")
    assert "regex" in msg and "'x'" in msg


def test_match_in_scopes_are_parsed_and_a_bad_one_names_its_key():
    from watchconfig import MatchIn

    cfg = parse_text(BASE + "    match:\n      all: [a]\n      in: {all: title, regex: both}\n", ENV)
    rule = cfg.searches[0].match
    assert (rule.all_in, rule.regex_in, rule.none_in) == (MatchIn.TITLE, MatchIn.BOTH, MatchIn.EITHER)
    msg = bad(BASE + "    match:\n      in: {all: body}\n")
    assert "Watch 'x'.match.in.all: expected one of title, description, both, either" in msg


@pytest.mark.parametrize(
    ("remove", "needle"),
    [("    term: a\n", "term"), ("    radius_km: 10\n", "radius_km")],
)
def test_missing_required_fields(remove: str, needle: str):
    msg = bad(BASE.replace(remove, ""))
    assert needle in msg and "'x'" in msg


NATIONWIDE = BASE.replace("    location: Leipzig\n    radius_km: 10\n", "")


def test_search_without_location_is_nationwide():
    s = parse_text(NATIONWIDE, ENV).searches[0]
    assert s.location is None and s.location_id is None and s.radius_km is None


@pytest.mark.parametrize("empty", ["    location:\n", "    location: null\n"])
def test_null_location_counts_as_absent(empty: str):
    s = parse_text(NATIONWIDE + empty, ENV).searches[0]
    assert s.location is None and s.radius_km is None


@pytest.mark.parametrize("empty", ['""', "'  '"])
def test_empty_location_is_an_error(empty: str):
    msg = bad(BASE.replace("Leipzig", empty))
    assert "'location'" in msg and "empty" in msg and "'x'" in msg


def test_radius_without_location_is_an_error():
    msg = bad(NATIONWIDE + "    radius_km: 10\n")
    assert "radius_km needs 'location' or 'location_id'" in msg and "'x'" in msg


def test_location_id_alone_needs_a_radius():
    assert "radius_km" in bad(NATIONWIDE + "    location_id: 4233\n")
    s = parse_text(NATIONWIDE + "    location_id: 4233\n    radius_km: 20\n", ENV).searches[0]
    assert s.location is None and s.location_id == 4233 and s.radius_km == 20


def test_location_without_radius_is_an_error():
    assert "radius_km" in bad(BASE.replace("    radius_km: 10\n", ""))


def test_missing_name_is_reported():
    assert "name" in bad(BASE.replace("name: x", "term0: x"))


def test_missing_chat_everywhere():
    msg = bad(BASE.replace("telegram: {default_chat_id: 1}", "telegram: {}"))
    assert "chat_id" in msg and "'x'" in msg


def test_missing_searches():
    assert "searches" in bad("telegram: {default_chat_id: 1}\n")


def test_unknown_keys_are_rejected():
    assert "regexp" in bad(BASE + "    match:\n      regexp: a\n")
    assert "colour" in bad(BASE + "    colour: red\n")


def test_duplicate_search_names():
    block = BASE.split("searches:\n")[1]
    assert "duplicate" in bad(BASE + block)


def test_price_min_above_max():
    assert "price" in bad(BASE + "    match:\n      price: {min: 5, max: 1}\n")


# ---- location resolution -------------------------------------------------------------
def cfg_for(text: str) -> Config:
    return parse_text(text, ENV)


def test_city_resolves_to_top_suggestion_and_is_logged(
    caplog: pytest.LogCaptureFixture
):
    w = World()
    caplog.set_level(logging.INFO)
    cfg = resolve_locations(cfg_for(BASE), KaClient(w.client, lambda s: None))
    s = cfg.searches[0]
    assert s.location_id == 4233 and s.location_label == "Leipzig - Sachsen"
    assert "Leipzig → 4233 (Leipzig - Sachsen)" in caplog.text
    assert "query=Leipzig" in str(w.ka_requests[0].url)


def test_nationwide_search_makes_no_lookup_request(
    caplog: pytest.LogCaptureFixture
):
    w = World()
    caplog.set_level(logging.INFO)
    cfg = resolve_locations(cfg_for(NATIONWIDE), KaClient(w.client, lambda s: None))
    assert w.ka_requests == [] and cfg.searches[0].location_id is None
    assert "x: no location, searching all of Germany" in caplog.text


def test_explicit_location_id_bypasses_lookup():
    w = World()
    text = BASE.replace("location: Leipzig", "location: Leipzig\n    location_id: 77")
    cfg = resolve_locations(cfg_for(text), KaClient(w.client, lambda s: None))
    assert cfg.searches[0].location_id == 77
    assert w.ka_requests == []


def test_unknown_city_is_a_startup_error():
    w = World()
    w.location_json = '{"_0": "Deutschland"}'
    with pytest.raises(ConfigError) as exc:
        resolve_locations(cfg_for(BASE.replace("Leipzig", "Xyzzyville")),
                          KaClient(w.client, lambda s: None))
    assert "'x'" in str(exc.value) and "Xyzzyville" in str(exc.value)


def test_empty_suggestions_is_a_startup_error():
    w = World()
    w.location_json = "{}"
    with pytest.raises(ConfigError):
        resolve_locations(cfg_for(BASE), KaClient(w.client, lambda s: None))


def test_lookup_failure_is_a_startup_error():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(ConfigError):
        resolve_locations(cfg_for(BASE), KaClient(client, lambda s: None))


def test_parse_config_accepts_dicts():
    cfg = parse_config(
        {"telegram": {"default_chat_id": "@chan"},
         "searches": [{"name": "a", "term": "b", "location_id": 1, "radius_km": 5}]},
        ENV,
    )
    assert cfg.searches[0].chat_id == "@chan"


def test_negative_group_chat_ids_are_accepted():
    cfg = parse_config(
        {"telegram": {"default_chat_id": -1006092183279, "admin_chat_id": -100123},
         "searches": [
             {"name": "a", "term": "b", "location_id": 1, "radius_km": 5},
             {"name": "c", "term": "d", "location_id": 1, "radius_km": 5,
              "chat_id": -1009999999999}]},
        ENV,
    )
    assert cfg.default_chat_id == -1006092183279 and cfg.admin_chat_id == -100123
    assert [x.chat_id for x in cfg.searches] == [-1006092183279, -1009999999999]


SEARCHES = [{"name": "a", "term": "b", "location_id": 1, "radius_km": 5}]


def parse_section(**settings: object) -> Config:
    return parse_kleinanzeigen(
        {**settings, "searches": SEARCHES},
        default_chat_id=1, admin_chat_id=None, bot_token="t",
    )


def test_source_settings_default_when_left_out():
    cfg = parse_section()
    assert (cfg.interval, cfg.max_pages, cfg.seed_pages, cfg.backoff_max) == (
        300.0, 5, 3, 21600.0)


def test_source_settings_are_read_from_the_section():
    cfg = parse_section(interval=90, max_pages=8, seed_pages=1, backoff_max=600)
    assert (cfg.interval, cfg.max_pages, cfg.seed_pages, cfg.backoff_max) == (90.0, 8, 1, 600.0)
    assert isinstance(cfg.max_pages, int) and isinstance(cfg.seed_pages, int)


@pytest.mark.parametrize(("key", "value", "message"), [
    ("interval", 59, "kleinanzeigen.interval: expected a number of seconds, at least 60"),
    ("interval", "fast", "kleinanzeigen.interval: expected"),
    ("interval", True, "kleinanzeigen.interval: expected"),
    ("max_pages", 0, "kleinanzeigen.max_pages: expected a number of pages, an integer"),
    ("max_pages", 2.5, "kleinanzeigen.max_pages: expected"),
    ("seed_pages", 0, "kleinanzeigen.seed_pages: expected"),
    ("seed_pages", False, "kleinanzeigen.seed_pages: expected"),
    ("backoff_max", 299, "kleinanzeigen.backoff_max: expected a number of seconds, at least 300"),
])
def test_invalid_source_settings_are_refused(key: str, value: object, message: str):
    with pytest.raises(ConfigError, match=message):
        parse_section(**{key: value})


def test_ad_type_defaults_to_any_and_accepts_the_three_values():
    assert parse_text(BASE, ENV).searches[0].ad_type == "any"
    for value in ("any", "offer", "seek"):
        cfg = parse_text(BASE + f"    ad_type: {value}\n", ENV)
        assert cfg.searches[0].ad_type == value


@pytest.mark.parametrize("value", ["wanted", "true", "''", "1", "Offer"])
def test_invalid_ad_type_names_the_allowed_values(value: str):
    msg = bad(BASE + f"    ad_type: {value}\n")
    assert "ad_type" in msg and "any, offer, seek" in msg and "'x'" in msg
