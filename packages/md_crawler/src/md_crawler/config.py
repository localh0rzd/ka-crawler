"""The `mydealz:` section of the config."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from watchconfig import (
    ConfigError,
    IncludeExclude,
    MatchRule,
    check_keys,
    flag,
    mapping,
    number,
    parse_chat_id,
    parse_match,
    parse_names,
)

from .models import ThreadType

DEFAULT_INTERVAL = 120.0  # seconds between polls of /alles (each wait is jittered by +-20 %)
MIN_INTERVAL = 30.0
DEFAULT_RECHECK_INTERVAL = 3600.0  # seconds between re-checks of a Hearted Thread
MIN_RECHECK_INTERVAL = 60.0
DEFAULT_EXPIRED_WATCH_DAYS = 30.0  # days an Expired Hearted Thread is still re-checked
DEFAULT_TYPES = frozenset({ThreadType.DEAL, ThreadType.VOUCHER})  # Discussions only when asked for


@dataclass(frozen=True)
class Watch:
    name: str
    chat_id: int | str
    match: MatchRule = field(default_factory=MatchRule)
    backfill: bool = False
    min_temperature: float | None = None
    groups: IncludeExclude = field(default_factory=IncludeExclude)  # by group url name
    merchants: IncludeExclude = field(default_factory=IncludeExclude)
    types: frozenset[ThreadType] = DEFAULT_TYPES
    free_only: bool = False
    exclude_local: bool = False

    def describe(self) -> str:
        """The rules in one line, for the startup log."""
        parts = ["types=" + ",".join(t for t in ThreadType if t in self.types)]
        if (price := self.match.price) is not None:
            if price.min is not None:
                parts.append(f"price>={price.min:g}")
            if price.max is not None:
                parts.append(f"price<={price.max:g}")
        if self.min_temperature is not None:
            parts.append(f"temperature>={self.min_temperature:g}")
        for label, rule in (("groups", self.groups), ("merchants", self.merchants)):
            if text := rule.describe():
                parts.append(f"{label} {text}")
        if self.free_only:
            parts.append("free_only")
        if self.exclude_local:
            parts.append("exclude_local")
        if text := self.match.describe():
            parts.append(f"match {text}")
        return "; ".join(parts)


@dataclass(frozen=True)
class Config:
    watches: tuple[Watch, ...]
    interval: float = DEFAULT_INTERVAL
    recheck_interval: float = DEFAULT_RECHECK_INTERVAL
    expired_watch_days: float = DEFAULT_EXPIRED_WATCH_DAYS
    admin_chat_id: int | str | None = None  # gets the warnings about blocks and layout changes


def _interval(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value < MIN_INTERVAL:
        raise ConfigError(
            f"mydealz.interval: expected a number of seconds, at least {MIN_INTERVAL:.0f}"
        )
    return float(value)


def _recheck_interval(value: Any) -> float:
    if (isinstance(value, bool) or not isinstance(value, int | float)
            or value < MIN_RECHECK_INTERVAL):
        raise ConfigError(
            "mydealz.recheck_interval: expected a number of seconds, "
            f"at least {MIN_RECHECK_INTERVAL:.0f}"
        )
    return float(value)


def _expired_watch_days(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise ConfigError("mydealz.expired_watch_days: expected a number of days, above 0")
    return float(value)


def _match(where: str, raw: Any) -> MatchRule:
    """Same `all` / `any` / `none` / `regex` / `price` as Kleinanzeigen (shared in watchconfig);
    prices cannot be negative."""
    return parse_match(where, raw, minimum_price=0)


def _types(where: str, raw: Any) -> frozenset[ThreadType]:
    if raw is None:
        return DEFAULT_TYPES
    if not isinstance(raw, list) or not raw or not all(isinstance(t, str) for t in raw):
        raise ConfigError(f"{where}: expected a non-empty list of {', '.join(ThreadType)}")
    known = ", ".join(ThreadType)
    chosen = {ThreadType.from_text(t) for t in raw}
    if None in chosen:
        unknown = sorted(t for t in raw if ThreadType.from_text(t) is None)
        raise ConfigError(f"{where}: unknown type(s) {', '.join(unknown)} (known: {known})")
    return frozenset(t for t in chosen if t is not None)


def parse_mydealz(
    raw: Any, *, default_chat_id: int | str | None, admin_chat_id: int | str | None = None,
    require_watches: bool = True,
) -> Config:
    """Validate the `mydealz:` section. `default_chat_id` / `admin_chat_id` are the `telegram.`
    ones. `require_watches=False` accepts an empty list (all Watches removed from the
    database)."""
    data = mapping("mydealz", raw if raw is not None else {})
    check_keys("mydealz", data, {"interval", "recheck_interval", "expired_watch_days", "watches"})
    interval = _interval(data["interval"]) if "interval" in data else DEFAULT_INTERVAL
    recheck_interval = (
        _recheck_interval(data["recheck_interval"])
        if "recheck_interval" in data else DEFAULT_RECHECK_INTERVAL
    )
    expired_watch_days = (
        _expired_watch_days(data["expired_watch_days"])
        if "expired_watch_days" in data else DEFAULT_EXPIRED_WATCH_DAYS
    )
    raw_watches = data.get("watches")
    if raw_watches is None and not require_watches:
        raw_watches = []
    if not isinstance(raw_watches, list) or (require_watches and not raw_watches):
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
            "name", "chat_id", "match", "backfill", "min_temperature", "groups",
            "merchants", "types", "free_only", "exclude_local",
        })
        chat = (
            parse_chat_id(f"{where}.chat_id", w["chat_id"])
            if w.get("chat_id") is not None
            else (default_chat_id if default_chat_id is not None else admin_chat_id)
        )
        if chat is None:
            raise ConfigError(f"{where}: no 'chat_id', and neither a default chat nor an Admin chat is set")
        watches.append(Watch(
            name=name,
            chat_id=chat,
            match=_match(f"{where}.match", w.get("match")),
            backfill=flag(f"{where}.backfill", w.get("backfill", False)),
            min_temperature=(
                number(f"{where}.min_temperature", w["min_temperature"])
                if w.get("min_temperature") is not None else None
            ),
            groups=parse_names(f"{where}.groups", w.get("groups")),
            merchants=parse_names(f"{where}.merchants", w.get("merchants")),
            types=_types(f"{where}.types", w.get("types")),
            free_only=flag(f"{where}.free_only", w.get("free_only", False)),
            exclude_local=flag(f"{where}.exclude_local", w.get("exclude_local", False)),
        ))
    return Config(tuple(watches), interval, recheck_interval, expired_watch_days, admin_chat_id)
