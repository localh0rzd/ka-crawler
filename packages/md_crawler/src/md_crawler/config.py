"""The `mydealz:` section of the config."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ka_crawler.config import ConfigError, MatchRule, parse_chat_id, parse_match

DEFAULT_INTERVAL = 120.0  # seconds between polls of /alles (each wait is jittered by +-20 %)
MIN_INTERVAL = 30.0


@dataclass(frozen=True)
class Watch:
    name: str
    chat_id: int | str
    match: MatchRule = field(default_factory=MatchRule)
    backfill: bool = False


@dataclass(frozen=True)
class Config:
    watches: tuple[Watch, ...]
    interval: float = DEFAULT_INTERVAL


def _check_keys(where: str, data: Mapping[str, Any], allowed: set[str]) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {', '.join(map(str, unknown))}")


def _mapping(where: str, value: Any) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where}: expected a mapping")
    return value


def _interval(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value < MIN_INTERVAL:
        raise ConfigError(
            f"mydealz.interval: expected a number of seconds, at least {MIN_INTERVAL:.0f}"
        )
    return float(value)


def _match(where: str, raw: Any) -> MatchRule:
    """Same `all` / `any` / `none` / `regex` as Kleinanzeigen (shared parser)."""
    if raw is not None:
        if "price" in _mapping(where, raw):
            raise ConfigError(f"{where}: price is not supported in match for mydealz")
        _check_keys(where, _mapping(where, raw), {"all", "any", "none", "regex"})
    return parse_match(where, raw)


def parse_mydealz(raw: Any, *, default_chat_id: int | str | None) -> Config:
    """Validate the `mydealz:` section. `default_chat_id` is `telegram.default_chat_id`."""
    data = _mapping("mydealz", raw if raw is not None else {})
    _check_keys("mydealz", data, {"interval", "watches"})
    interval = _interval(data["interval"]) if "interval" in data else DEFAULT_INTERVAL
    raw_watches = data.get("watches")
    if not isinstance(raw_watches, list) or not raw_watches:
        raise ConfigError("mydealz.watches: at least one watch is required")
    watches: list[Watch] = []
    names: set[str] = set()
    for i, raw_watch in enumerate(raw_watches):
        w = _mapping(f"watches[{i}]", raw_watch)
        name = w.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"watches[{i}]: 'name' is required")
        where = f"watch '{name}'"
        if name in names:
            raise ConfigError(f"{where}: duplicate watch name")
        names.add(name)
        _check_keys(where, w, {"name", "chat_id", "match", "backfill"})
        chat = (
            parse_chat_id(f"{where}.chat_id", w["chat_id"])
            if w.get("chat_id") is not None else default_chat_id
        )
        if chat is None:
            raise ConfigError(f"{where}: no 'chat_id' and no telegram.default_chat_id configured")
        backfill = w.get("backfill", False)
        if not isinstance(backfill, bool):
            raise ConfigError(f"{where}.backfill: expected true or false")
        watches.append(Watch(name, chat, _match(f"{where}.match", w.get("match")), backfill))
    return Config(tuple(watches), interval)
