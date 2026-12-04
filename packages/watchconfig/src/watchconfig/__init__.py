"""Watch config shared by every Source: config errors, chat ids and the text match rule."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

__all__ = [
    "ConfigError",
    "MatchRule",
    "check_keys",
    "mapping",
    "parse_chat_id",
    "parse_match",
    "terms",
]


class ConfigError(Exception):
    """Invalid configuration; the message is meant for the user."""


@dataclass(frozen=True)
class MatchRule:
    """The text filter of a Watch: `all` terms must all appear, `any` needs at least one, `none`
    must not appear (case-insensitive substrings), and `regex` (compiled case-insensitively)
    must find something."""

    all: tuple[str, ...] = ()
    any: tuple[str, ...] = ()
    none: tuple[str, ...] = ()
    regex: re.Pattern[str] | None = None

    def matches(self, text: str) -> bool:
        haystack = text.casefold()
        if any(term.casefold() not in haystack for term in self.all):
            return False
        if self.any and not any(term.casefold() in haystack for term in self.any):
            return False
        if any(term.casefold() in haystack for term in self.none):
            return False
        return self.regex is None or self.regex.search(text) is not None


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


def parse_match(where: str, raw: Any) -> MatchRule:
    """Parse a `match:` block (`all` / `any` / `none` / `regex`); None gives the empty rule."""
    if raw is None:
        return MatchRule()
    data = mapping(where, raw)
    check_keys(where, data, {"all", "any", "none", "regex"})
    regex: re.Pattern[str] | None = None
    if data.get("regex") is not None:
        if not isinstance(data["regex"], str):
            raise ConfigError(f"{where}.regex: expected a string")
        try:
            regex = re.compile(data["regex"], re.IGNORECASE)
        except re.error as exc:
            raise ConfigError(f"{where}.regex: invalid regular expression: {exc}") from exc
    return MatchRule(
        all=terms(f"{where}.all", data.get("all", [])),
        any=terms(f"{where}.any", data.get("any", [])),
        none=terms(f"{where}.none", data.get("none", [])),
        regex=regex,
    )
