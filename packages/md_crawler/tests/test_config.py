from __future__ import annotations

import pytest
from ka_crawler.config import ConfigError

from md_crawler.config import DEFAULT_INTERVAL, parse_mydealz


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


def test_price_is_not_part_of_match_for_mydealz():
    with pytest.raises(ConfigError, match="price is not supported in match"):
        parse({"watches": [{"name": "a", "match": {"price": {"max": 5}}}]})
