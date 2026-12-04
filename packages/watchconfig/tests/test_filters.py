"""Shared validation helpers: numbers, flags, price ranges and include/exclude blocks."""

import pytest

from watchconfig import (
    ConfigError,
    IncludeExclude,
    MatchRule,
    PriceRange,
    flag,
    number,
    parse_include_exclude,
    parse_match,
    parse_names,
    parse_price_range,
)


def test_number_accepts_numbers_only_and_enforces_the_minimum():
    assert number("w", 3) == 3.0 and number("w", 2.5, minimum=0) == 2.5
    for bad in ("3", True, None):
        with pytest.raises(ConfigError, match="w: expected a number"):
            number("w", bad)
    with pytest.raises(ConfigError, match="w: must not be below 0"):
        number("w", -1, minimum=0)


def test_flag_accepts_booleans_only():
    assert flag("w", True) is True
    with pytest.raises(ConfigError, match="w: expected true or false"):
        flag("w", "yes")


def test_a_price_range_contains_inclusive_bounds_and_never_excludes_a_missing_price():
    r = PriceRange(5, 10)
    assert r.contains(5) and r.contains(10) and not r.contains(4.99) and not r.contains(10.01)
    assert r.contains(None) and PriceRange().contains(1e9)


def test_parse_price_range_checks_keys_values_and_order():
    assert parse_price_range("p", None) == PriceRange()
    assert parse_price_range("p", {"max": 3}) == PriceRange(None, 3.0)
    with pytest.raises(ConfigError, match="p: min is larger than max"):
        parse_price_range("p", {"min": 4, "max": 3})
    with pytest.raises(ConfigError, match="p: unknown key"):
        parse_price_range("p", {"cheap": 1})
    with pytest.raises(ConfigError, match=r"p\.min: must not be below 0"):
        parse_price_range("p", {"min": -1}, minimum=0)


def test_parse_names_is_case_insensitive_and_rejects_overlap_and_unknown_keys():
    rule = parse_names("g", {"include": ["Food"], "exclude": "Ebay"})
    assert rule.include == ("Food",) and rule.exclude == ("Ebay",)
    assert rule.allows("food") and not rule.allows("EBAY") and not rule.allows(None)
    assert IncludeExclude(exclude=("x",)).allows(None)
    with pytest.raises(ConfigError, match="g: 'Food' in both include and exclude"):
        parse_names("g", {"include": ["Food"], "exclude": ["food"]})
    with pytest.raises(ConfigError, match="g: unknown key"):
        parse_names("g", {"only": []})


def test_parse_include_exclude_takes_any_value_parser():
    def ints(where: str, value: object) -> tuple[int, ...]:
        return tuple(value) if isinstance(value, list) else ()  # type: ignore[arg-type]

    assert parse_include_exclude("c", {"include": [1], "exclude": [2]}, ints) == ((1,), (2,))
    with pytest.raises(ConfigError, match="c: 1 in both"):
        parse_include_exclude("c", {"include": [1], "exclude": [1]}, ints)


def test_describe_lists_only_the_parts_that_are_set():
    assert IncludeExclude(("a", "b"), ("c",)).describe() == "include=a,b exclude=c"
    assert IncludeExclude().describe() == ""
    rule = parse_match("m", {"any": ["sony"], "none": ["x", "y"], "regex": "a+"})
    assert rule.describe() == "any=sony none=x,y regex=a+"
    assert MatchRule().describe() == ""
