"""Watch config shared by every Source: config errors, chat ids and the text match rule."""

from __future__ import annotations

import re
from collections.abc import Callable, Hashable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "ConfigError",
    "IncludeExclude",
    "MatchRule",
    "PriceRange",
    "number",
    "flag",
    "parse_include_exclude",
    "parse_names",
    "parse_price_range",
    "check_keys",
    "mapping",
    "parse_chat_id",
    "parse_match",
    "terms",
]


class ConfigError(Exception):
    """Invalid configuration; the message is meant for the user."""


@dataclass(frozen=True)
class PriceRange:
    """Inclusive price bounds, either may be missing."""

    min: float | None = None
    max: float | None = None

    def contains(self, price: float | None) -> bool:
        """A missing price is never outside the range."""
        if price is None:
            return True
        return (self.min is None or price >= self.min) and (self.max is None or price <= self.max)


@dataclass(frozen=True)
class MatchRule:
    """The text filter of a Watch: `all` terms must all appear, `any` needs at least one, `none`
    must not appear (case-insensitive substrings), and `regex` (compiled case-insensitively)
    must find something. `price` is a separate list-page rule, not part of `matches` (a missing
    price is never excluded); a Source applies it where it knows the price."""

    all: tuple[str, ...] = ()
    any: tuple[str, ...] = ()
    none: tuple[str, ...] = ()
    regex: re.Pattern[str] | None = None
    price: PriceRange | None = None

    def matches(self, text: str) -> bool:
        haystack = text.casefold()
        if any(term.casefold() not in haystack for term in self.all):
            return False
        if self.any and not any(term.casefold() in haystack for term in self.any):
            return False
        if any(term.casefold() in haystack for term in self.none):
            return False
        return self.regex is None or self.regex.search(text) is not None

    def hits(self, text: str, bold: Callable[[str], str] = lambda part: part) -> tuple[str, ...]:
        """The Match reason of `text`: what it hit in this rule, ready to show. First the `all`
        terms found, then the `any` terms found, then the distinct pieces of text the `regex`
        found (as found, whitespace runs folded to one space, in „…“ quotes). A term found as a
        whole word somewhere is shown as configured; one found only inside longer words is shown
        as the first such word, as found, with the part it hit passed through `bold`. A regex
        find that starts or ends inside a word is widened the same way. Each of the three has no
        duplicates, compared case-insensitively. `none` is never part of it. Empty for a rule
        without `all` / `any` / `regex`, or when nothing was hit; it does not say whether the
        rule matches (see `matches`)."""
        haystack = text.casefold()
        found = [
            *_distinct(_term_hit(text, t, bold) for t in self.all if t.casefold() in haystack),
            *_distinct(_term_hit(text, t, bold) for t in self.any if t.casefold() in haystack),
        ]
        if self.regex is not None:
            finds = (_widened(text, m.start(), m.end(), bold)
                     for m in self.regex.finditer(text) if m.group(0).strip())
            found.extend(f"„{find}“" for find in _distinct(finds))
        return tuple(found)

    def describe(self) -> str:
        """The rule's non-empty parts in one line, e.g. `any=sony,bose none=defekt` (for logs)."""
        parts = [f"{label}={','.join(values)}"
                 for label, values in (("all", self.all), ("any", self.any), ("none", self.none))
                 if values]
        if self.regex is not None:
            parts.append(f"regex={self.regex.pattern}")
        return " ".join(parts)


_WORD = re.compile(r"\w")


def _is_word(text: str, index: int) -> bool:
    return 0 <= index < len(text) and _WORD.match(text, index) is not None


def _inside_word(text: str, start: int, end: int) -> bool:
    """Whether text[start:end] begins or ends in the middle of a word."""
    return ((_is_word(text, start - 1) and _is_word(text, start))
            or (_is_word(text, end - 1) and _is_word(text, end)))


def _widened(text: str, start: int, end: int, bold: Callable[[str], str]) -> str:
    """text[start:end], whitespace folded; when it begins or ends inside a word, the whole
    word(s) with the hit part passed through `bold`."""
    hit = " ".join(text[start:end].split())
    if not _inside_word(text, start, end):
        return hit
    left, right = start, end
    while _is_word(text, left - 1):
        left -= 1
    while _is_word(text, right):
        right += 1
    return text[left:start] + bold(hit) + text[end:right]


def _term_hit(text: str, term: str, bold: Callable[[str], str]) -> str:
    """The term as configured if the text has it as a whole word, else the first word it is
    part of, with the term's part passed through `bold`."""
    spots = [(m.start(), m.end()) for m in re.finditer(re.escape(term), text, re.IGNORECASE)]
    if not spots or any(not _inside_word(text, start, end) for start, end in spots):
        return term
    return _widened(text, *spots[0], bold)


def _distinct(values: Iterable[str]) -> list[str]:
    """The values in order, each duplicate (compared case-insensitively) dropped after its first."""
    seen: dict[str, str] = {}
    for value in values:
        seen.setdefault(value.casefold(), value)
    return list(seen.values())


@dataclass(frozen=True)
class IncludeExclude:
    """Names a value must be among (`include`, when given) and must not be among (`exclude`),
    compared case-insensitively. A missing value fails `include` and passes `exclude`."""

    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    _include: frozenset[str] = field(init=False, repr=False, compare=False, default=frozenset())
    _exclude: frozenset[str] = field(init=False, repr=False, compare=False, default=frozenset())

    def __post_init__(self) -> None:
        object.__setattr__(self, "_include", frozenset(v.casefold() for v in self.include))
        object.__setattr__(self, "_exclude", frozenset(v.casefold() for v in self.exclude))

    def allows(self, value: str | None) -> bool:
        folded = value.casefold() if value else None
        if self._include and (folded is None or folded not in self._include):
            return False
        return folded is None or folded not in self._exclude

    def describe(self) -> str:
        parts = [f"{label}={','.join(values)}"
                 for label, values in (("include", self.include), ("exclude", self.exclude))
                 if values]
        return " ".join(parts)


def check_keys(where: str, data: Mapping[str, Any], allowed: set[str]) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {', '.join(map(str, unknown))}")


def mapping(where: str, value: Any) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where}: expected a mapping")
    return value


def terms(where: str, value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{where}: expected a list of strings")
    return tuple(value)


def parse_chat_id(where: str, value: Any) -> int | str:
    if isinstance(value, bool) or not isinstance(value, int | str) or value == "":
        raise ConfigError(f"{where}: expected a chat id (number or @channelname)")
    return value


def parse_match(where: str, raw: Any, *, minimum_price: float | None = None) -> MatchRule:
    """Parse a `match:` block (`all` / `any` / `none` / `regex` / `price`); None gives the empty
    rule. `minimum_price` is the lowest value `price.min` / `price.max` may take (default: any)."""
    if raw is None:
        return MatchRule()
    data = mapping(where, raw)
    check_keys(where, data, {"all", "any", "none", "regex", "price"})
    regex: re.Pattern[str] | None = None
    if data.get("regex") is not None:
        if not isinstance(data["regex"], str):
            raise ConfigError(f"{where}.regex: expected a string")
        try:
            regex = re.compile(data["regex"], re.IGNORECASE)
        except re.error as exc:
            raise ConfigError(f"{where}.regex: invalid regular expression: {exc}") from exc
    price = (
        parse_price_range(f"{where}.price", data["price"], minimum=minimum_price)
        if data.get("price") is not None else None
    )
    return MatchRule(
        price=price,
        all=terms(f"{where}.all", data.get("all", [])),
        any=terms(f"{where}.any", data.get("any", [])),
        none=terms(f"{where}.none", data.get("none", [])),
        regex=regex,
    )


def number(where: str, value: Any, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(f"{where}: expected a number")
    if minimum is not None and value < minimum:
        raise ConfigError(f"{where}: must not be below {minimum:g}")
    return float(value)


def flag(where: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where}: expected true or false")
    return value


def parse_price_range(where: str, raw: Any, *, minimum: float | None = None) -> PriceRange:
    """A `{min, max}` block (both optional); None gives the empty range."""
    if raw is None:
        return PriceRange()
    data = mapping(where, raw)
    check_keys(where, data, {"min", "max"})
    low = number(f"{where}.min", data["min"], minimum=minimum) if data.get("min") is not None else None
    high = number(f"{where}.max", data["max"], minimum=minimum) if data.get("max") is not None else None
    if low is not None and high is not None and low > high:
        raise ConfigError(f"{where}: min is larger than max")
    return PriceRange(low, high)


def parse_include_exclude[T: Hashable](
    where: str,
    raw: Any,
    parse_values: Callable[[str, Any], tuple[T, ...]],
    *,
    describe: Callable[[list[T]], str] = lambda both: ", ".join(map(repr, both)),
    key: Callable[[T], Hashable] = lambda v: v,
) -> tuple[tuple[T, ...], tuple[T, ...]]:
    """The shape shared by every `{include, exclude}` block: only those two keys, each parsed by
    `parse_values(where, value)` (it receives None when absent), and no value (by `key`) in both."""
    if raw is None:
        return (), ()
    data = mapping(where, raw)
    check_keys(where, data, {"include", "exclude"})
    include = parse_values(f"{where}.include", data.get("include"))
    exclude = parse_values(f"{where}.exclude", data.get("exclude"))
    excluded = {key(v) for v in exclude}
    both = [v for v in dict.fromkeys(include) if key(v) in excluded]
    if both:
        raise ConfigError(f"{where}: {describe(both)} in both include and exclude")
    return include, exclude


def parse_names(where: str, raw: Any) -> IncludeExclude:
    """An `{include, exclude}` block of names, compared case-insensitively."""
    include, exclude = parse_include_exclude(
        where, raw, lambda w, v: terms(w, [] if v is None else v), key=str.casefold
    )
    return IncludeExclude(include, exclude)
