"""YAML configuration loading and validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from watchconfig import ConfigError, check_keys, mapping, parse_chat_id
from watchconfig import MatchRule as TextRule
from watchconfig import parse_match as parse_text_match

VALID_RADII = (5, 10, 20, 30, 50, 100, 150, 200)


@dataclass(frozen=True)
class PriceRange:
    min: float | None = None
    max: float | None = None


@dataclass(frozen=True)
class MatchRule(TextRule):
    """The shared text rule plus Kleinanzeigen's price range."""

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
    data = mapping(where, raw)
    check_keys(where, data, {"include", "exclude"})
    include = _category_ids(f"{where}.include", data.get("include"))
    exclude = _category_ids(f"{where}.exclude", data.get("exclude"))
    both = sorted(set(include) & set(exclude))
    if both:
        raise ConfigError(
            f"{where}: category id(s) {', '.join(map(str, both))} in both include and exclude"
        )
    return Categories(include=include, exclude=exclude)


def parse_match(where: str, raw: Any) -> MatchRule:
    """The shared text rule plus `price`, which only Kleinanzeigen has."""
    if raw is None:
        return MatchRule()
    data = mapping(where, raw)
    check_keys(where, data, {"all", "any", "none", "regex", "price"})
    text = parse_text_match(where, {k: v for k, v in data.items() if k != "price"})
    price: PriceRange | None = None
    if data.get("price") is not None:
        p = mapping(f"{where}.price", data["price"])
        check_keys(f"{where}.price", p, {"min", "max"})
        lo = _number(f"{where}.price.min", p["min"]) if p.get("min") is not None else None
        hi = _number(f"{where}.price.max", p["max"]) if p.get("max") is not None else None
        if lo is not None and hi is not None and lo > hi:
            raise ConfigError(f"{where}.price: min is larger than max")
        price = PriceRange(lo, hi)
    return MatchRule(all=text.all, any=text.any, none=text.none, regex=text.regex, price=price)


def parse_kleinanzeigen(
    raw: Any,
    *,
    default_chat_id: int | str | None,
    admin_chat_id: int | str | None,
    bot_token: str | None,
) -> Config:
    """Validate the `kleinanzeigen:` section of the config. The chats and the token belong to
    the shared `telegram:` section; they are passed in and kept on the returned Config."""
    data = mapping("kleinanzeigen", raw if raw is not None else {})
    check_keys("kleinanzeigen", data, {"searches"})
    raw_searches = data.get("searches")
    if not isinstance(raw_searches, list) or not raw_searches:
        raise ConfigError("kleinanzeigen.searches: at least one search is required")
    searches: list[Search] = []
    names: set[str] = set()
    for i, raw_search in enumerate(raw_searches):
        s = mapping(f"searches[{i}]", raw_search)
        name = s.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"searches[{i}]: 'name' is required")
        where = f"search '{name}'"
        if name in names:
            raise ConfigError(f"{where}: duplicate search name")
        names.add(name)
        check_keys(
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
        chat = parse_chat_id(f"{where}.chat_id", s["chat_id"]) if s.get("chat_id") is not None else default_chat_id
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
                match=parse_match(f"{where}.match", s.get("match")),
                categories=_parse_categories(f"{where}.categories", s.get("categories")),
            )
        )
    return Config(tuple(searches), bot_token, admin_chat_id, default_chat_id)
