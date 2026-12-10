"""Pure seam: Thread + Watch -> bool, one test group per filter."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import re

import pytest
from watchconfig import IncludeExclude, MatchRule, PriceRange

from md_crawler.config import Watch
from md_crawler.matcher import matches as matches_with_description
from md_crawler.matcher import passes_list_rules
from md_crawler.models import Thread
from md_crawler.parser import parse_threads


@pytest.fixture
def thread(fixture_text: Callable[[str], str]) -> Thread:
    """A plain Deal (alles.html, 2888968): Joybuy, group elektronik, 51.99 EUR, 0 degrees."""
    return parse_threads(fixture_text("alles.html"))[0]


def matches(w: Watch, t: Thread, description: str = "") -> bool:
    return matches_with_description(w, t, description)


def watch(**fields: Any) -> Watch:
    return Watch("w", 1, **fields)


def test_an_empty_watch_matches_a_deal_and_the_title_rule_still_applies(thread: Thread):
    assert matches(watch(), thread)
    assert matches(watch(match=MatchRule(any=("joybuy",))), thread)
    assert not matches(watch(match=MatchRule(none=("joybuy",))), thread)


# price ---------------------------------------------------------------------------------------


def test_price_bounds_are_inclusive(thread: Thread):
    assert matches(watch(match=MatchRule(price=PriceRange(51.99, 51.99))), thread)
    assert not matches(watch(match=MatchRule(price=PriceRange(max=51.98))), thread)
    assert not matches(watch(match=MatchRule(price=PriceRange(min=52))), thread)


def test_a_thread_without_price_is_not_excluded_by_price(thread: Thread):
    free_text = replace(thread, price=None)
    assert matches(watch(match=MatchRule(price=PriceRange(10, 20))), free_text)


# min_temperature -----------------------------------------------------------------------------


def test_min_temperature_needs_at_least_that_many_degrees(thread: Thread):
    assert matches(watch(min_temperature=100), replace(thread, temperature=100))
    assert not matches(watch(min_temperature=100), replace(thread, temperature=99.9))
    assert not matches(watch(min_temperature=1), thread)  # 0 degrees


# groups --------------------------------------------------------------------------------------


def test_groups_include_and_exclude_by_url_name(thread: Thread):
    assert matches(watch(groups=IncludeExclude(include=("elektronik", "food"))), thread)
    assert not matches(watch(groups=IncludeExclude(include=("food",))), thread)
    assert not matches(watch(groups=IncludeExclude(exclude=("elektronik",))), thread)
    assert matches(watch(groups=IncludeExclude(exclude=("food",))), thread)


def test_group_names_are_compared_case_insensitively(thread: Thread):
    assert matches(watch(groups=IncludeExclude(include=("Elektronik",))), thread)


def test_a_thread_without_group_fails_include_but_passes_exclude(thread: Thread):
    bare = replace(thread, group_url_name=None, group_name=None)
    assert not matches(watch(groups=IncludeExclude(include=("elektronik",))), bare)
    assert matches(watch(groups=IncludeExclude(exclude=("elektronik",))), bare)


# merchants -----------------------------------------------------------------------------------


def test_merchants_include_and_exclude_case_insensitively(thread: Thread):
    assert matches(watch(merchants=IncludeExclude(include=("JOYBUY",))), thread)
    assert not matches(watch(merchants=IncludeExclude(include=("Amazon",))), thread)
    assert not matches(watch(merchants=IncludeExclude(exclude=("joybuy",))), thread)
    assert matches(watch(merchants=IncludeExclude(exclude=("Amazon",))), thread)


def test_a_thread_without_merchant_fails_include_but_passes_exclude(thread: Thread):
    bare = replace(thread, merchant_name=None)
    assert not matches(watch(merchants=IncludeExclude(include=("Joybuy",))), bare)
    assert matches(watch(merchants=IncludeExclude(exclude=("Joybuy",))), bare)


# types ---------------------------------------------------------------------------------------


def test_default_types_are_deal_and_voucher_and_discussions_are_skipped(
    fixture_text: Callable[[str], str],
):
    """voucher_discussion.html: 2 Vouchers and 3 Discussions, captured live from
    /alles?page=6 and /diskussion (/alles itself never lists Discussions)."""
    threads = parse_threads(fixture_text("voucher_discussion.html"))
    assert sorted(t.type for t in threads) == ["Discussion"] * 3 + ["Voucher"] * 2
    kept = [t.type for t in threads if matches(watch(), t)]
    assert kept == ["Voucher", "Voucher"]


def test_types_can_be_narrowed_or_widened(
    fixture_text: Callable[[str], str], thread: Thread
):
    threads = parse_threads(fixture_text("voucher_discussion.html"))
    discussion = next(t for t in threads if t.type == "Discussion")
    voucher = next(t for t in threads if t.type == "Voucher")
    assert matches(watch(types=frozenset({"discussion"})), discussion)
    assert not matches(watch(types=frozenset({"discussion"})), voucher)
    assert not matches(watch(types=frozenset({"voucher"})), thread)


# free_only -----------------------------------------------------------------------------------


def test_free_only_takes_price_zero_and_free_vouchers_only(
    thread: Thread, fixture_text: Callable[[str], str]
):
    free_only = watch(free_only=True)
    assert not matches(free_only, thread)  # 51.99 EUR
    assert matches(free_only, replace(thread, price=0.0))
    assert not matches(free_only, replace(thread, price=None))  # unknown price is not free
    vouchers = [t for t in parse_threads(fixture_text("voucher_discussion.html"))
                if t.type == "Voucher"]
    assert not any(matches(free_only, t) for t in vouchers)  # 2 EUR off / 18 % off
    assert matches(free_only, replace(vouchers[0], percentage=100))
    assert matches(free_only, replace(vouchers[0], price=0.0))


def test_a_discussion_is_never_free_even_with_price_zero(fixture_text: Callable[[str], str]):
    """Discussion 2506012 of voucher_discussion.html has `price: 0` on the site."""
    discussion = next(t for t in parse_threads(fixture_text("voucher_discussion.html"))
                      if t.thread_id == "2506012")
    assert discussion.price == 0 and discussion.type == "Discussion"
    assert not matches(watch(free_only=True, types=frozenset({"discussion"})), discussion)
    assert matches(watch(types=frozenset({"discussion"})), discussion)


# exclude_local -------------------------------------------------------------------------------


def test_exclude_local_skips_local_threads_unless_national(thread: Thread):
    w = watch(exclude_local=True)
    assert matches(w, thread)
    assert not matches(w, replace(thread, is_local=True, is_national=False))
    assert matches(w, replace(thread, is_local=True, is_national=True))
    assert matches(watch(), replace(thread, is_local=True, is_national=False))


def test_filters_combine_with_and(thread: Thread):
    w = watch(match=MatchRule(price=PriceRange(max=60)), min_temperature=10, groups=IncludeExclude(include=("elektronik",)))
    assert not matches(w, thread)  # 0 degrees
    assert matches(w, replace(thread, temperature=10))


def test_match_runs_over_title_plus_description(thread: Thread):
    rule = watch(match=MatchRule(all=("joybuy", "gutschein")))  # title has Joybuy, not "gutschein"
    assert not matches(rule, thread, "nichts")
    assert matches(rule, thread, "Mit GUTSCHEIN")
    assert matches(watch(match=MatchRule(regex=re.compile(r"code \w+", re.I))), thread, "Code ABC")
    assert not matches(watch(match=MatchRule(none=("defekt",))), thread, "leider defekt")


def test_passes_list_rules_ignores_the_match_rule_but_not_the_other_rules(thread: Thread):
    assert passes_list_rules(watch(match=MatchRule(all=("steht nirgends",))), thread)
    assert not passes_list_rules(watch(match=MatchRule(price=PriceRange(max=10))), thread)


def test_an_expired_thread_is_never_a_match(thread: Thread):
    assert matches(watch(), thread)
    assert not matches(watch(), replace(thread, is_expired=True))


def test_the_title_and_the_description_are_matched_per_the_scope_of_each_matcher(thread: Thread):
    from watchconfig import MatchIn

    title_word = thread.title.split()[0].lower()
    in_title = watch(match=MatchRule(all=(title_word,), all_in=MatchIn.TITLE))
    in_description = watch(match=MatchRule(all=(title_word,), all_in=MatchIn.DESCRIPTION))
    assert matches(in_title, thread, "")
    assert not matches(in_description, thread, "")
    assert matches(in_description, thread, f"mit {title_word}")
    scoped_none = watch(match=MatchRule(none=("defekt",), none_in=MatchIn.TITLE))
    assert matches(scoped_none, thread, "defekt")  # only in the description: not rejected
