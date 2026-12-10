import re

import pytest

from watchconfig import ConfigError, MatchIn, MatchRule, parse_match


def test_no_match_block_is_an_empty_rule_that_matches_everything():
    rule = parse_match("watch 'a'.match", None)
    assert (rule.all, rule.any, rule.none, rule.regex) == ((), (), (), None)
    assert rule.matches("anything", "")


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
    assert rule.matches("rennrad OVP", "")
    assert not rule.matches("rennrad", "")


def test_any_needs_at_least_one_term():
    rule = MatchRule(any=("sony", "bose"))
    assert rule.matches("BOSE QC", "")
    assert not rule.matches("jbl", "")


def test_none_terms_must_not_appear():
    rule = MatchRule(none=("defekt",))
    assert rule.matches("ganz", "")
    assert not rule.matches("DEFEKT!", "")


def test_regex_must_find_something():
    rule = parse_match("m", {"regex": r"\b(52|54) ?cm\b"})
    assert rule.matches("Rahmen 54 CM", "")
    assert not rule.matches("Rahmen 56 cm", "")


def test_all_parts_are_combined():
    rule = parse_match("m", {"all": ["rad"], "any": ["ovp"], "none": ["defekt"], "regex": r"\d+"})
    assert rule.matches("rad ovp 54", "")
    assert not rule.matches("rad ovp", "")
    assert not rule.matches("rad ovp 54 defekt", "")


def test_parse_match_reads_a_price_range_and_its_minimum():
    from watchconfig import PriceRange

    assert parse_match("m", None).price is None
    assert parse_match("m", {"price": {"min": 1, "max": 5}}).price == PriceRange(1.0, 5.0)
    assert parse_match("m", {"price": {"min": -3}}).price == PriceRange(-3.0, None)  # default: any
    with pytest.raises(ConfigError, match="m.price.min: must not be below 0"):
        parse_match("m", {"price": {"min": -3}}, minimum_price=0)
    with pytest.raises(ConfigError, match="m.price: min is larger than max"):
        parse_match("m", {"price": {"min": 9, "max": 1}})


def _hits(raw: object, text: str) -> tuple[str, ...]:
    return parse_match("m", raw).hits(text, "")


def test_hits_lists_all_then_any_then_regex_finds():
    rule = {"all": ["unbenutzt"], "any": ["OVP", "originalverpackt"], "regex": r"\b(52|54) ?cm\b"}
    text = "Unbenutzt, ovp und originalverpackt, 54 cm breit"
    assert _hits(rule, text) == ("unbenutzt", "OVP", "originalverpackt", "„54 cm“")


def test_hits_shows_terms_as_configured_and_regex_finds_as_found():
    assert _hits({"any": ["ovp"], "regex": r"\d+ ?cm"}, "OVP, 54CM") == ("ovp", "„54CM“")


def test_hits_names_only_the_any_terms_that_are_in_the_text():
    assert _hits({"any": ["sony", "bose", "jbl"]}, "Bose Kopfhörer") == ("bose",)


def test_hits_drops_duplicates_case_insensitively_within_each_list():
    rule = {"all": ["ovp", "OVP"], "any": ["Neu", "neu"], "regex": r"\d+ ?cm"}
    assert _hits(rule, "ovp neu 54 cm, 54 CM, 60 cm") == ("ovp", "Neu", "„54 cm“", "„60 cm“")


def test_hits_lists_every_distinct_regex_find():
    assert _hits({"regex": r"\b(52|54) ?cm\b"}, "52 cm oder 54 cm, auch 52 cm") == (
        "„52 cm“", "„54 cm“")


def test_hits_folds_whitespace_of_a_regex_find_into_one_line():
    assert _hits({"regex": r"54\s+cm"}, "54 \n  cm") == ("„54 cm“",)


def test_hits_never_names_none_terms():
    assert _hits({"any": ["a"], "none": ["defekt"]}, "a, nicht defekt") == ("a",)


def test_hits_is_empty_for_an_empty_rule_or_without_a_hit():
    assert _hits(None, "irgendein Text") == ()
    assert _hits({"none": ["x"]}, "irgendein Text") == ()
    assert _hits({"any": ["ovp"], "regex": r"\d+ cm"}, "nichts") == ()


def test_hits_ignores_an_empty_regex_find():
    assert _hits({"regex": r"x*"}, "abc") == ()


def _bold(part: str) -> str:
    return f"<{part}>"


def test_hits_shows_a_term_found_only_inside_a_word_as_that_word_with_the_part_bold():
    rule = parse_match("m", {"any": ["anc", "ovp"]})
    assert rule.hits("Super Balance, OVPs", "", _bold) == ("Bal<anc>e", "<OVP>s")


def test_hits_shows_a_term_as_configured_when_it_is_a_whole_word_somewhere():
    rule = parse_match("m", {"any": ["ANC"]})
    assert rule.hits("Balance und anc", "", _bold) == ("ANC",)


def test_hits_widens_a_regex_find_that_ends_inside_a_word():
    rule = parse_match("m", {"regex": r"rahmen( ?\d+)?"})
    assert rule.hits("Rahmen 54cm, Rahmenhöhe", "", _bold) == ("„<Rahmen 54>cm“", "„<Rahmen>höhe“")


def test_hits_without_bold_shows_the_whole_word_plainly():
    assert _hits({"all": ["verpackt"]}, "Originalverpackt") == ("Originalverpackt",)


# ---- where each matcher looks (`in:`) -----------------------------------------------------------
def _in(**scopes: str) -> dict[str, object]:
    return {"in": scopes}


def test_every_matcher_looks_either_by_default():
    rule = parse_match("m", {"all": ["a"]})
    assert (rule.all_in, rule.any_in, rule.none_in, rule.regex_in) == (MatchIn.EITHER,) * 4
    assert parse_match("m", {"in": None}).all_in is MatchIn.EITHER
    assert parse_match("m", {"in": {}}).regex_in is MatchIn.EITHER


def test_in_is_parsed_per_matcher():
    rule = parse_match("m", _in(all="title", any="description", none="both", regex="either"))
    assert (rule.all_in, rule.any_in, rule.none_in, rule.regex_in) == (
        MatchIn.TITLE, MatchIn.DESCRIPTION, MatchIn.BOTH, MatchIn.EITHER)
    assert parse_match("m", _in(none="title")).all_in is MatchIn.EITHER


@pytest.mark.parametrize(("raw", "message"), [
    ({"in": {"all": "body"}}, r"m\.in\.all: expected one of title, description, both, either"),
    ({"in": {"regex": 3}}, r"m\.in\.regex: expected one of title, description, both, either"),
    ({"in": {"title": "title"}}, r"m\.in: unknown key\(s\) title"),
    ({"in": ["all"]}, r"m\.in: expected a mapping"),
])
def test_a_bad_in_block_names_the_key(raw: dict[str, object], message: str):
    with pytest.raises(ConfigError, match=message):
        parse_match("m", raw)


def _matches(raw: dict[str, object], title: str, description: str) -> bool:
    return parse_match("m", raw).matches(title, description)


@pytest.mark.parametrize(("scope", "title", "description", "expected"), [
    ("title", "Sony XM4", "", True),
    ("title", "", "Sony XM4", False),
    ("description", "", "sony", True),
    ("description", "Sony", "", False),
    ("either", "Sony", "", True),
    ("either", "", "SONY", True),
    ("either", "", "", False),
    ("both", "Sony", "Sony", True),
    ("both", "Sony", "", False),
    ("both", "", "Sony", False),
])
def test_all_term_must_appear_per_its_scope(scope: str, title: str, description: str,
                                            expected: bool):
    assert _matches({"all": ["sony"], **_in(all=scope)}, title, description) is expected


def test_all_terms_are_checked_one_by_one_across_the_texts_when_either():
    rule = {"all": ["sony", "xm4"]}
    assert _matches(rule, "Sony", "XM4") and not _matches(rule, "Sony", "Bose")
    assert not _matches({**rule, **_in(all="title")}, "Sony", "XM4")
    assert _matches({**rule, **_in(all="both")}, "Sony XM4", "xm4 sony")


@pytest.mark.parametrize(("scope", "title", "description", "expected"), [
    ("title", "bose", "sony", False),
    ("title", "sony", "bose", True),
    ("description", "sony", "bose", False),
    ("description", "bose", "sony", True),
    ("either", "bose", "sony", True),
    ("either", "x", "y", False),
    ("both", "sony", "x", False),
    ("both", "sony", "Sony!", True),
])
def test_any_term_must_appear_per_its_scope(scope: str, title: str, description: str,
                                            expected: bool):
    assert _matches({"any": ["sony"], **_in(any=scope)}, title, description) is expected


@pytest.mark.parametrize(("scope", "title", "description", "expected"), [
    ("either", "defekt", "", False),
    ("either", "", "defekt", False),
    ("either", "ok", "ok", True),
    ("title", "defekt", "ok", False),
    ("title", "ok", "defekt", True),  # only in the description: not rejected
    ("description", "defekt", "ok", True),
    ("description", "ok", "defekt", False),
    ("both", "defekt", "ok", True),  # rejected only when it appears in both
    ("both", "defekt", "defekt", False),
])
def test_none_term_rejects_only_where_it_appears_per_its_scope(
    scope: str, title: str, description: str, expected: bool
):
    assert _matches({"none": ["defekt"], **_in(none=scope)}, title, description) is expected


@pytest.mark.parametrize(("scope", "title", "description", "expected"), [
    ("title", r"xm4", "", True),
    ("title", "", "xm4", False),
    ("description", "xm4", "", False),
    ("description", "", "XM4", True),
    ("either", "", "xm4", True),
    ("both", "xm4", "", False),
    ("both", "xm4", "xm4", True),
])
def test_regex_must_find_per_its_scope(scope: str, title: str, description: str, expected: bool):
    assert _matches({"regex": r"\bxm4\b", **_in(regex=scope)}, title, description) is expected


def test_the_texts_are_searched_separately_not_as_one_string():
    # a term spanning the end of the title and the start of the description is not found
    assert not _matches({"all": ["rad\nrot"]}, "Rennrad", "rot")
    assert not _matches({"regex": r"rad\s*rot"}, "Rennrad", "rot")


def _scoped_hits(raw: dict[str, object], title: str, description: str) -> tuple[str, ...]:
    return parse_match("m", raw).hits(title, description, _bold)


def test_hits_count_a_term_only_where_it_appears_per_its_scope():
    assert _scoped_hits({"any": ["sony", "bose"], **_in(any="title")}, "Sony", "Bose") == ("sony",)
    assert _scoped_hits({"any": ["sony", "bose"], **_in(any="description")}, "Sony", "Bose") == (
        "bose",)
    assert _scoped_hits({"any": ["sony", "bose"]}, "Sony", "Bose") == ("sony", "bose")
    assert _scoped_hits({"all": ["sony"], **_in(all="both")}, "Sony", "") == ()
    assert _scoped_hits({"all": ["sony"], **_in(all="both")}, "Sony", "sony") == ("sony",)


def test_hits_show_a_term_as_configured_if_a_whole_word_in_any_counted_text_else_from_the_first():
    # a whole word in any counted text wins; else the first word it is part of
    assert _scoped_hits({"all": ["anc"]}, "Balance", "mit anc") == ("anc",)
    assert _scoped_hits({"all": ["anc"]}, "Balance", "Ancona") == ("Bal<anc>e",)
    assert _scoped_hits({"all": ["anc"], **_in(all="description")}, "Balance", "mit anc") == (
        "anc",)


def test_hits_regex_finds_come_from_the_scoped_texts_title_first_without_duplicates():
    rule = {"regex": r"\d+ ?cm"}
    assert _scoped_hits(rule, "54 cm", "52cm und 54 CM") == ("„54 cm“", "„52cm“")
    assert _scoped_hits({**rule, **_in(regex="description")}, "54 cm", "52cm") == ("„52cm“",)
    assert _scoped_hits({**rule, **_in(regex="title")}, "54 cm", "52cm") == ("„54 cm“",)
    assert _scoped_hits({**rule, **_in(regex="both")}, "54 cm", "nichts") == ()


def test_describe_lists_only_non_default_scopes():
    assert parse_match("m", {"all": ["a"]}).describe() == "all=a"
    rule = parse_match("m", {"all": ["a"], "regex": "x", **_in(all="title", regex="description",
                                                                none="either")})
    assert rule.describe() == "all=a regex=x in=all:title,regex:description"
