"""YAML configuration loading and validation."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

VALID_RADII = (5, 10, 20, 30, 50, 100, 150, 200)
TOKEN_ENV = "TELEGRAM_BOT_TOKEN"


class ConfigError(Exception):
    """Invalid configuration; the message is meant for the user."""


@dataclass(frozen=True)
class PriceRange:
    min: float | None = None
    max: float | None = None


@dataclass(frozen=True)
class MatchRule:
    all: tuple[str, ...] = ()
    any: tuple[str, ...] = ()
    none: tuple[str, ...] = ()
    regex: re.Pattern[str] | None = None
    price: PriceRange | None = None


@dataclass(frozen=True)
class Categories:
    """Category filter of a search. `include` / `exclude` are the configured ids; the rest is
    filled in at startup by `resolve_categories`: `allowed` (whitelist mode: only these ids) or
    else `denied` (everything but these ids), and `url_id`, the one id Kleinanzeigen filters
    for us (only with a single include id that is a real whitelist)."""

    include: tuple[int, ...] = ()
    exclude: tuple[int, ...] = ()
    allowed: frozenset[int] | None = None
    denied: frozenset[int] = frozenset()
    url_id: int | None = None

    def allows(self, category_id: int | None) -> bool:
        """No or unreadable category id: allowed."""
        if category_id is None:
            return True
        if self.allowed is not None:
            return category_id in self.allowed
        return category_id not in self.denied


@dataclass(frozen=True)
class Search:
    name: str
    term: str
    radius_km: int | None  # None: no location, all of Germany
    chat_id: int | str
    location: str | None = None
    location_id: int | None = None
    location_label: str | None = None
    private_only: bool = False
    backfill: bool = False
    match: MatchRule = field(default_factory=MatchRule)
    categories: Categories = field(default_factory=Categories)


@dataclass(frozen=True)
class Config:
    searches: tuple[Search, ...]
    bot_token: str | None
    admin_chat_id: int | str | None = None
    default_chat_id: int | str | None = None


def _check_keys(where: str, data: Mapping[str, Any], allowed: set[str]) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {', '.join(map(str, unknown))}")


def _mapping(where: str, value: Any) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where}: expected a mapping")
    return value


def _terms(where: str, value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{where}: expected a list of strings")
    return tuple(value)


def _chat(where: str, value: Any) -> int | str:
    if isinstance(value, bool) or not isinstance(value, int | str) or value == "":
        raise ConfigError(f"{where}: expected a chat id (number or @channelname)")
    return value


def _number(where: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(f"{where}: expected a number")
    return float(value)


def _bool(where: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where}: expected true or false")
    return value


def _category_ids(where: str, value: Any) -> tuple[int, ...]:
    if value is None:
        return ()
    if isinstance(value, int) and not isinstance(value, bool):
        value = [value]
    if not isinstance(value, list):
        raise ConfigError(f"{where}: expected a category id or a list of category ids")
    for v in value:
        if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
            raise ConfigError(f"{where}: category ids must be positive integers, got {v!r}")
    return tuple(dict.fromkeys(value))


def _parse_categories(where: str, raw: Any) -> Categories:
    if raw is None:
        return Categories()
    data = _mapping(where, raw)
    _check_keys(where, data, {"include", "exclude"})
    include = _category_ids(f"{where}.include", data.get("include"))
    exclude = _category_ids(f"{where}.exclude", data.get("exclude"))
    both = sorted(set(include) & set(exclude))
    if both:
        raise ConfigError(
            f"{where}: category id(s) {', '.join(map(str, both))} in both include and exclude"
        )
    return Categories(include=include, exclude=exclude)


def _parse_match(where: str, raw: Any) -> MatchRule:
    if raw is None:
        return MatchRule()
    data = _mapping(where, raw)
    _check_keys(where, data, {"all", "any", "none", "regex", "price"})
    regex: re.Pattern[str] | None = None
    if data.get("regex") is not None:
        if not isinstance(data["regex"], str):
            raise ConfigError(f"{where}.regex: expected a string")
        try:
            regex = re.compile(data["regex"], re.IGNORECASE)
        except re.error as exc:
            raise ConfigError(f"{where}.regex: invalid regular expression: {exc}") from exc
    price: PriceRange | None = None
    if data.get("price") is not None:
        p = _mapping(f"{where}.price", data["price"])
        _check_keys(f"{where}.price", p, {"min", "max"})
        lo = _number(f"{where}.price.min", p["min"]) if p.get("min") is not None else None
        hi = _number(f"{where}.price.max", p["max"]) if p.get("max") is not None else None
        if lo is not None and hi is not None and lo > hi:
            raise ConfigError(f"{where}.price: min is larger than max")
        price = PriceRange(lo, hi)
    return MatchRule(
        all=_terms(f"{where}.all", data.get("all", [])),
        any=_terms(f"{where}.any", data.get("any", [])),
        none=_terms(f"{where}.none", data.get("none", [])),
        regex=regex,
        price=price,
    )


def parse_config(raw: Any, env: Mapping[str, str], *, require_token: bool = True) -> Config:
    data = _mapping("config", raw if raw is not None else {})
    _check_keys("config", data, {"telegram", "searches"})
    tg = _mapping("telegram", data.get("telegram") or {})
    _check_keys("telegram", tg, {"default_chat_id", "admin_chat_id"})
    default_chat = _chat("telegram.default_chat_id", tg["default_chat_id"]) if tg.get("default_chat_id") is not None else None
    admin_chat = _chat("telegram.admin_chat_id", tg["admin_chat_id"]) if tg.get("admin_chat_id") is not None else None

    token = env.get(TOKEN_ENV) or None
    if require_token and token is None:
        raise ConfigError(f"environment variable {TOKEN_ENV} is not set")

    raw_searches = data.get("searches")
    if not isinstance(raw_searches, list) or not raw_searches:
        raise ConfigError("searches: at least one search is required")
    searches: list[Search] = []
    names: set[str] = set()
    for i, raw_search in enumerate(raw_searches):
        s = _mapping(f"searches[{i}]", raw_search)
        name = s.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"searches[{i}]: 'name' is required")
        where = f"search '{name}'"
        if name in names:
            raise ConfigError(f"{where}: duplicate search name")
        names.add(name)
        _check_keys(
            where, s,
            {"name", "term", "location", "location_id", "radius_km", "chat_id",
             "private_only", "backfill", "match", "categories"},
        )
        term = s.get("term")
        if not isinstance(term, str) or not term.strip():
            raise ConfigError(f"{where}: 'term' is required")
        location = s.get("location")
        location_id = s.get("location_id")
        if location is not None and not isinstance(location, str):
            raise ConfigError(f"{where}: 'location' must be a city name")
        if location_id is not None and (isinstance(location_id, bool) or not isinstance(location_id, int)):
            raise ConfigError(f"{where}: 'location_id' must be an integer")
        if location == "" or (isinstance(location, str) and not location.strip()):
            raise ConfigError(f"{where}: 'location' must not be empty (omit it to search all of Germany)")
        radius = s.get("radius_km")
        if location is None and location_id is None:  # nationwide
            if radius is not None:
                raise ConfigError(
                    f"{where}: radius_km needs 'location' or 'location_id' "
                    "(without either, the search covers all of Germany)"
                )
        else:
            if radius is None:
                raise ConfigError(f"{where}: 'radius_km' is required")
            if isinstance(radius, bool) or radius not in VALID_RADII:
                raise ConfigError(
                    f"{where}: radius_km {radius!r} is invalid, must be one of "
                    + "/".join(map(str, VALID_RADII))
                )
        chat = _chat(f"{where}.chat_id", s["chat_id"]) if s.get("chat_id") is not None else default_chat
        if chat is None:
            raise ConfigError(f"{where}: no 'chat_id' and no telegram.default_chat_id configured")
        searches.append(
            Search(
                name=name,
                term=term.strip(),
                radius_km=int(radius) if radius is not None else None,
                chat_id=chat,
                location=location,
                location_id=location_id,
                private_only=_bool(f"{where}.private_only", s.get("private_only", False)),
                backfill=_bool(f"{where}.backfill", s.get("backfill", False)),
                match=_parse_match(f"{where}.match", s.get("match")),
                categories=_parse_categories(f"{where}.categories", s.get("categories")),
            )
        )
    return Config(tuple(searches), token, admin_chat, default_chat)


def load_config(path: Path, env: Mapping[str, str], *, require_token: bool = True) -> Config:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc.strerror}") from exc
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"config file {path} is not valid YAML: {exc}") from exc
    return parse_config(raw, env, require_token=require_token)
