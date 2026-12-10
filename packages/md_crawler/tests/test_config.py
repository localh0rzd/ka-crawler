from __future__ import annotations

import pytest
from watchconfig import ConfigError, PriceRange

from md_crawler.config import (
    DEFAULT_EXPIRED_WATCH_DAYS,
    DEFAULT_INTERVAL,
    DEFAULT_RECHECK_INTERVAL,
    parse_mydealz,
)


def parse(raw: object, default_chat: int | None = 1):
    return parse_mydealz(raw, default_chat_id=default_chat)


def test_a_watch_has_name_chat_match_and_backfill():
    cfg = parse({"watches": [{
        "name": "tech", "chat_id": 7, "backfill": True,
        "match": {"all": ["Kopfhörer"], "any": ["Sony", "Bose"], "none": ["defekt"],
                  "regex": r"\bANC\b"},
    }]})
    [w] = cfg.watches
    assert (w.name, w.chat_id, w.backfill) == ("tech", 7, True)
    assert w.match.all == ("Kopfhörer",) and w.match.any == ("Sony", "Bose")
    assert w.match.none == ("defekt",)
    assert w.match.regex is not None and w.match.regex.flags & 2  # re.IGNORECASE


def test_defaults_interval_two_minutes_chat_from_telegram_section_no_backfill():
    cfg = parse({"watches": [{"name": "all"}]})
    assert cfg.interval == DEFAULT_INTERVAL == 120.0
    [w] = cfg.watches
    assert w.chat_id == 1 and w.backfill is False
    assert (w.match.all, w.match.any, w.match.none, w.match.regex) == ((), (), (), None)


def test_interval_is_in_seconds():
    assert parse({"interval": 90, "watches": [{"name": "a"}]}).interval == 90.0


@pytest.mark.parametrize("interval", [0, 10, -5, "2m", True])
def test_a_missing_or_too_short_interval_is_rejected(interval: object):
    with pytest.raises(ConfigError, match="mydealz.interval"):
        parse({"interval": interval, "watches": [{"name": "a"}]})


def test_at_least_one_watch_is_required():
    with pytest.raises(ConfigError, match="mydealz.watches"):
        parse({})
    with pytest.raises(ConfigError, match="mydealz.watches"):
        parse({"watches": []})


def test_a_watch_needs_a_unique_name():
    with pytest.raises(ConfigError, match=r"watches\[0\].*'name'"):
        parse({"watches": [{"match": {}}]})
    with pytest.raises(ConfigError, match="duplicate watch name"):
        parse({"watches": [{"name": "a"}, {"name": "a"}]})


def test_a_watch_without_chat_and_without_default_chat_is_rejected():
    with pytest.raises(ConfigError, match="no 'chat_id'"):
        parse({"watches": [{"name": "a"}]}, default_chat=None)


def test_unknown_keys_and_bad_values_are_rejected():
    with pytest.raises(ConfigError, match="mydealz: unknown key.*polling"):
        parse({"polling": 1, "watches": [{"name": "a"}]})
    with pytest.raises(ConfigError, match="watch 'a': unknown key.*colour"):
        parse({"watches": [{"name": "a", "colour": "red"}]})
    with pytest.raises(ConfigError, match="backfill"):
        parse({"watches": [{"name": "a", "backfill": "yes"}]})
    with pytest.raises(ConfigError, match="regular expression"):
        parse({"watches": [{"name": "a", "match": {"regex": "("}}]})


def test_a_watch_level_price_is_an_unknown_key():
    with pytest.raises(ConfigError, match="watch 'a': unknown key.*price"):
        parse({"watches": [{"name": "a", "price": {"max": 5}}]})


# --- the remaining Watch fields (all optional) -------------------------------------------------


def one(**fields: object):
    [w] = parse({"watches": [{"name": "a", **fields}]}).watches
    return w


def test_an_empty_watch_has_no_filters_and_the_default_types():
    w = one()
    assert w.match.price is None and w.min_temperature is None
    assert w.groups.include == () and w.groups.exclude == ()
    assert w.merchants.include == () and w.merchants.exclude == ()
    assert w.types == frozenset({"deal", "voucher"})
    assert w.free_only is False and w.exclude_local is False


def test_price_min_max_temperature_free_only_and_exclude_local_are_read():
    w = one(match={"price": {"min": 5, "max": 20.5}}, min_temperature=100, free_only=True,
            exclude_local=True)
    assert (w.match.price, w.min_temperature) == (PriceRange(5.0, 20.5), 100.0)
    assert w.free_only is True and w.exclude_local is True


def test_price_may_have_only_one_bound_and_equal_bounds_are_fine():
    assert one(match={"price": {"max": 9}}).match.price == PriceRange(None, 9.0)
    assert one(match={"price": {"min": 9}}).match.price == PriceRange(9.0, None)
    assert one(match={"price": {"min": 9, "max": 9}}).match.price == PriceRange(9.0, 9.0)


def test_price_min_above_max_is_rejected():
    with pytest.raises(ConfigError, match="watch 'a'.match.price: min is larger than max"):
        one(match={"price": {"min": 10, "max": 5}})


@pytest.mark.parametrize("price", [{"min": "5"}, {"max": True}, {"min": -1}, {"cheap": 1}, 5])
def test_a_bad_price_is_rejected(price: object):
    with pytest.raises(ConfigError, match="watch 'a'.match.price"):
        one(match={"price": price})


def test_a_negative_price_bound_is_rejected():
    with pytest.raises(ConfigError, match=r"watch 'a'.match.price.min: must not be below 0"):
        one(match={"price": {"min": -1}})
    with pytest.raises(ConfigError, match=r"watch 'a'.match.price.max: must not be below 0"):
        one(match={"price": {"max": -0.5}})


@pytest.mark.parametrize("value", ["hot", True, "100"])
def test_a_bad_min_temperature_is_rejected(value: object):
    with pytest.raises(ConfigError, match="min_temperature"):
        one(min_temperature=value)


def test_groups_and_merchants_take_include_and_exclude_lists():
    w = one(groups={"include": ["food", "gaming"], "exclude": ["reisen"]},
            merchants={"include": "Amazon", "exclude": ["Ebay"]})
    assert w.groups.include == ("food", "gaming") and w.groups.exclude == ("reisen",)
    assert w.merchants.include == ("Amazon",) and w.merchants.exclude == ("Ebay",)


@pytest.mark.parametrize("field", ["groups", "merchants"])
def test_the_same_value_in_include_and_exclude_is_rejected_case_insensitively(field: str):
    with pytest.raises(ConfigError, match=f"watch 'a'.{field}: 'Food' in both include and exclude"):
        one(**{field: {"include": ["Food"], "exclude": ["food"]}})


@pytest.mark.parametrize("field", ["groups", "merchants"])
def test_unknown_keys_and_non_lists_in_groups_and_merchants_are_rejected(field: str):
    with pytest.raises(ConfigError, match=f"{field}: unknown key.*only"):
        one(**{field: {"only": ["x"]}})
    with pytest.raises(ConfigError, match=f"{field}.include"):
        one(**{field: {"include": [1]}})


def test_types_are_case_insensitive_and_replace_the_default():
    assert one(types=["Discussion"]).types == frozenset({"discussion"})
    assert one(types=["deal", "VOUCHER", "discussion"]).types == frozenset(
        {"deal", "voucher", "discussion"})


@pytest.mark.parametrize("types", [["coupon"], [], "deal", [1]])
def test_unknown_or_empty_types_are_rejected(types: object):
    with pytest.raises(ConfigError, match="watch 'a'.types"):
        one(types=types)


@pytest.mark.parametrize("field", ["free_only", "exclude_local"])
def test_boolean_fields_must_be_booleans(field: str):
    with pytest.raises(ConfigError, match=field):
        one(**{field: "yes"})


def test_a_watch_describes_its_rules_for_the_startup_log():
    w = parse({"watches": [{
        "name": "x", "min_temperature": 50, "types": ["deal"],
        "free_only": True, "groups": {"include": ["food"]}, "merchants": {"exclude": ["Ebay"]},
        "exclude_local": True, "match": {"any": ["sony"], "price": {"max": 20}}}]}).watches[0]
    text = w.describe()
    for part in ("types=deal", "price<=20", "temperature>=50", "free_only",
                 "groups include=food", "merchants exclude=Ebay", "exclude_local",
                 "match any=sony"):
        assert part in text
    assert "types=deal,voucher" in parse({"watches": [{"name": "e"}]}).watches[0].describe()


def test_recheck_interval_defaults_to_one_hour_and_expired_watch_days_to_thirty():
    cfg = parse({"watches": [{"name": "a"}]})
    assert cfg.recheck_interval == DEFAULT_RECHECK_INTERVAL == 3600.0
    assert cfg.expired_watch_days == DEFAULT_EXPIRED_WATCH_DAYS == 30.0


def test_recheck_interval_is_in_seconds_and_expired_watch_days_in_days():
    cfg = parse({"recheck_interval": 1800, "expired_watch_days": 7, "watches": [{"name": "a"}]})
    assert cfg.recheck_interval == 1800.0 and cfg.expired_watch_days == 7.0


@pytest.mark.parametrize("value", [0, 59, -5, "1h", True, None])
def test_a_bad_recheck_interval_is_rejected(value: object):
    with pytest.raises(ConfigError, match="mydealz.recheck_interval"):
        parse({"recheck_interval": value, "watches": [{"name": "a"}]})


@pytest.mark.parametrize("value", [0, -1, "30d", True, None])
def test_bad_expired_watch_days_are_rejected(value: object):
    with pytest.raises(ConfigError, match="mydealz.expired_watch_days"):
        parse({"expired_watch_days": value, "watches": [{"name": "a"}]})


def test_match_in_scopes_are_parsed_and_a_bad_one_names_its_key():
    from watchconfig import MatchIn

    config = parse({"watches": [{"name": "w", "match": {"none": ["x"], "in": {"none": "title"}}}]})
    assert config.watches[0].match.none_in is MatchIn.TITLE
    with pytest.raises(ConfigError, match=r"watch 'w'\.match\.in\.any: expected one of"):
        parse({"watches": [{"name": "w", "match": {"in": {"any": "x"}}}]})
