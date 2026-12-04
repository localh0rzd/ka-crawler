import re

import pytest

from watchconfig import ConfigError, MatchRule, parse_match


def test_no_match_block_is_an_empty_rule_that_matches_everything():
    rule = parse_match("watch 'a'.match", None)
    assert (rule.all, rule.any, rule.none, rule.regex) == ((), (), (), None)
    assert rule.matches("anything")


def test_terms_are_lists_and_a_single_string_is_one_term():
    rule = parse_match("m", {"all": "a", "any": ["b", "c"], "none": []})
    assert rule.all == ("a",) and rule.any == ("b", "c") and rule.none == ()


def test_regex_is_compiled_case_insensitively():
    rule = parse_match("m", {"regex": r"\b54 ?cm\b"})
    assert rule.regex is not None and rule.regex.flags & re.IGNORECASE


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("text", "w: expected a mapping"),
        ({"regexp": "a"}, "w: unknown key.*regexp"),
        ({"price": 5}, r"w\.price: expected a mapping"),
        ({"regex": 5}, r"w\.regex: expected a string"),
        ({"regex": "("}, r"w\.regex: invalid regular expression"),
        ({"all": 5}, r"w\.all: expected a list of strings"),
        ({"any": [1]}, r"w\.any: expected a list of strings"),
        ({"none": {"a": 1}}, r"w\.none: expected a list of strings"),
    ],
)
def test_parse_match_rejects_invalid_blocks(raw: object, message: str):
    with pytest.raises(ConfigError, match=message):
        parse_match("w", raw)


def test_all_terms_must_appear_case_insensitively():
    rule = MatchRule(all=("Rad", "ovp"))
    assert rule.matches("rennrad OVP")
    assert not rule.matches("rennrad")


def test_any_needs_at_least_one_term():
    rule = MatchRule(any=("sony", "bose"))
    assert rule.matches("BOSE QC")
    assert not rule.matches("jbl")


def test_none_terms_must_not_appear():
    rule = MatchRule(none=("defekt",))
    assert rule.matches("ganz")
    assert not rule.matches("DEFEKT!")


def test_regex_must_find_something():
    rule = parse_match("m", {"regex": r"\b(52|54) ?cm\b"})
    assert rule.matches("Rahmen 54 CM")
    assert not rule.matches("Rahmen 56 cm")


def test_all_parts_are_combined():
    rule = parse_match("m", {"all": ["rad"], "any": ["ovp"], "none": ["defekt"], "regex": r"\d+"})
    assert rule.matches("rad ovp 54")
    assert not rule.matches("rad ovp")
    assert not rule.matches("rad ovp 54 defekt")


def test_parse_match_reads_a_price_range_and_its_minimum():
    from watchconfig import PriceRange

    assert parse_match("m", None).price is None
    assert parse_match("m", {"price": {"min": 1, "max": 5}}).price == PriceRange(1.0, 5.0)
    assert parse_match("m", {"price": {"min": -3}}).price == PriceRange(-3.0, None)  # default: any
    with pytest.raises(ConfigError, match="m.price.min: must not be below 0"):
        parse_match("m", {"price": {"min": -3}}, minimum_price=0)
    with pytest.raises(ConfigError, match="m.price: min is larger than max"):
        parse_match("m", {"price": {"min": 9, "max": 1}})
