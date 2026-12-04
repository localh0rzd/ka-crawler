"""The `mydealz:` section of the config."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from watchconfig import (
    ConfigError,
    MatchRule,
    check_keys,
    mapping,
    parse_chat_id,
    parse_match,
    terms,
)

DEFAULT_INTERVAL = 120.0  # seconds between polls of /alles (each wait is jittered by +-20 %)
MIN_INTERVAL = 30.0
THREAD_TYPES = ("deal", "voucher", "discussion")  # Thread.type, lower-cased
DEFAULT_TYPES = frozenset({"deal", "voucher"})  # Discussions only when asked for


@dataclass(frozen=True)
class IncludeExclude:
    """`include` (when given, the value must be one of them) and `exclude` (must not be one of
    them); compared case-insensitively. A Thread without a value fails `include` and passes
    `exclude`."""

    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()

    def allows(self, value: str | None) -> bool:
        folded = value.casefold() if value else None
        if self.include and (folded is None or folded not in {v.casefold() for v in self.include}):
            return False
        return folded is None or folded not in {v.casefold() for v in self.exclude}


@dataclass(frozen=True)
class Watch:
    name: str
    chat_id: int | str
    match: MatchRule = field(default_factory=MatchRule)
    backfill: bool = False
    price_min: float | None = None  # a Thread without a price is never excluded by these
    price_max: float | None = None
    min_temperature: float | None = None
    groups: IncludeExclude = field(default_factory=IncludeExclude)  # by group url name
    merchants: IncludeExclude = field(default_factory=IncludeExclude)
    types: frozenset[str] = DEFAULT_TYPES
    free_only: bool = False
    exclude_local: bool = False

    def describe(self) -> str:
        """The rules in one line, for the startup log."""
        parts = [f"types={','.join(t for t in THREAD_TYPES if t in self.types)}"]
        if self.price_min is not None:
            parts.append(f"price>={self.price_min:g}")
        if self.price_max is not None:
            parts.append(f"price<={self.price_max:g}")
        if self.min_temperature is not None:
            parts.append(f"temperature>={self.min_temperature:g}")
        for label, rule in (("groups", self.groups), ("merchants", self.merchants)):
            if rule.include:
                parts.append(f"{label}+{','.join(rule.include)}")
            if rule.exclude:
                parts.append(f"{label}-{','.join(rule.exclude)}")
        if self.free_only:
            parts.append("free_only")
        if self.exclude_local:
            parts.append("exclude_local")
        m = self.match
        for label, values in (("all", m.all), ("any", m.any), ("none", m.none)):
            if values:
                parts.append(f"{label}={','.join(values)}")
        if m.regex is not None:
            parts.append(f"regex={m.regex.pattern}")
        return " ".join(parts)


@dataclass(frozen=True)
class Config:
    watches: tuple[Watch, ...]
    interval: float = DEFAULT_INTERVAL


def _interval(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value < MIN_INTERVAL:
        raise ConfigError(
            f"mydealz.interval: expected a number of seconds, at least {MIN_INTERVAL:.0f}"
        )
    return float(value)


def _match(where: str, raw: Any) -> MatchRule:
    """Same `all` / `any` / `none` / `regex` as Kleinanzeigen (shared in watchconfig)."""
    if raw is not None and "price" in mapping(where, raw):
        raise ConfigError(f"{where}: price is not supported in match for mydealz")
    return parse_match(where, raw)


def _number(where: str, value: Any, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(f"{where}: expected a number")
    if minimum is not None and value < minimum:
        raise ConfigError(f"{where}: must not be below {minimum:g}")
    return float(value)


def _price(where: str, raw: Any) -> tuple[float | None, float | None]:
    if raw is None:
        return None, None
    data = mapping(where, raw)
    check_keys(where, data, {"min", "max"})
    low = _number(f"{where}.min", data["min"], minimum=0) if data.get("min") is not None else None
    high = _number(f"{where}.max", data["max"], minimum=0) if data.get("max") is not None else None
    if low is not None and high is not None and low > high:
        raise ConfigError(f"{where}: min {low:g} is above max {high:g}")
    return low, high


def _include_exclude(where: str, raw: Any) -> IncludeExclude:
    if raw is None:
        return IncludeExclude()
    data = mapping(where, raw)
    check_keys(where, data, {"include", "exclude"})
    rule = IncludeExclude(
        terms(f"{where}.include", data.get("include", [])),
        terms(f"{where}.exclude", data.get("exclude", [])),
    )
    excluded = {v.casefold() for v in rule.exclude}
    for value in rule.include:
        if value.casefold() in excluded:
            raise ConfigError(f"{where}: '{value}' is in both include and exclude")
    return rule


def _types(where: str, raw: Any) -> frozenset[str]:
    if raw is None:
        return DEFAULT_TYPES
    if not isinstance(raw, list) or not raw or not all(isinstance(t, str) for t in raw):
        raise ConfigError(f"{where}: expected a non-empty list of {', '.join(THREAD_TYPES)}")
    chosen = {t.strip().casefold() for t in raw}
    unknown = sorted(chosen - set(THREAD_TYPES))
    if unknown:
        raise ConfigError(
            f"{where}: unknown type(s) {', '.join(unknown)} (known: {', '.join(THREAD_TYPES)})"
        )
    return frozenset(chosen)


def _flag(where: str, raw: Any) -> bool:
    if raw is None:
        return False
    if not isinstance(raw, bool):
        raise ConfigError(f"{where}: expected true or false")
    return raw


def parse_mydealz(raw: Any, *, default_chat_id: int | str | None) -> Config:
    """Validate the `mydealz:` section. `default_chat_id` is `telegram.default_chat_id`."""
    data = mapping("mydealz", raw if raw is not None else {})
    check_keys("mydealz", data, {"interval", "watches"})
    interval = _interval(data["interval"]) if "interval" in data else DEFAULT_INTERVAL
    raw_watches = data.get("watches")
    if not isinstance(raw_watches, list) or not raw_watches:
        raise ConfigError("mydealz.watches: at least one watch is required")
    watches: list[Watch] = []
    names: set[str] = set()
    for i, raw_watch in enumerate(raw_watches):
        w = mapping(f"watches[{i}]", raw_watch)
        name = w.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"watches[{i}]: 'name' is required")
        where = f"watch '{name}'"
        if name in names:
            raise ConfigError(f"{where}: duplicate watch name")
        names.add(name)
        check_keys(where, w, {
            "name", "chat_id", "match", "backfill", "price", "min_temperature", "groups",
            "merchants", "types", "free_only", "exclude_local",
        })
        chat = (
            parse_chat_id(f"{where}.chat_id", w["chat_id"])
            if w.get("chat_id") is not None else default_chat_id
        )
        if chat is None:
            raise ConfigError(f"{where}: no 'chat_id' and no telegram.default_chat_id configured")
        backfill = w.get("backfill", False)
        if not isinstance(backfill, bool):
            raise ConfigError(f"{where}.backfill: expected true or false")
        price_min, price_max = _price(f"{where}.price", w.get("price"))
        min_temperature = (
            _number(f"{where}.min_temperature", w["min_temperature"])
            if w.get("min_temperature") is not None else None
        )
        watches.append(Watch(
            name, chat, _match(f"{where}.match", w.get("match")), backfill,
            price_min, price_max, min_temperature,
            _include_exclude(f"{where}.groups", w.get("groups")),
            _include_exclude(f"{where}.merchants", w.get("merchants")),
            _types(f"{where}.types", w.get("types")),
            _flag(f"{where}.free_only", w.get("free_only")),
            _flag(f"{where}.exclude_local", w.get("exclude_local")),
        ))
    return Config(tuple(watches), interval)
