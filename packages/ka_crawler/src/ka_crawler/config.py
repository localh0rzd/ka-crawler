"""YAML configuration loading and validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from watchconfig import (
    ConfigError,
    MatchRule,
    check_keys,
    flag,
    mapping,
    parse_chat_id,
    parse_include_exclude,
    parse_match,
)

VALID_RADII = (5, 10, 20, 30, 50, 100, 150, 200)

DEFAULT_INTERVAL = 300.0  # seconds between polls of a search (each wait is jittered by +-30 %)
MIN_INTERVAL = 60.0
DEFAULT_MAX_PAGES = 5  # result pages a normal poll reads while it has not reached a known listing
DEFAULT_SEED_PAGES = 3  # result pages read on a search's first run
DEFAULT_BACKOFF_MAX = 6 * 3600.0  # longest wait after repeated failures or blocks, in seconds
MIN_BACKOFF_MAX = 300.0  # the first back-off step (`cycle.BACKOFF_BASE`)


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
    price_required: bool = False  # drop listings whose price has no amount ("VB" alone, none)
    shipping: Literal["any", "shippable", "pickup_only"] = "any"
    ad_type: Literal["any", "offer", "seek"] = "any"  # Angebote / Gesuche; filtered by the site
    backfill: bool = False
    match: MatchRule = field(default_factory=MatchRule)
    categories: Categories = field(default_factory=Categories)


@dataclass(frozen=True)
class Config:
    searches: tuple[Search, ...]
    bot_token: str | None
    admin_chat_id: int | str | None = None
    default_chat_id: int | str | None = None
    interval: float = DEFAULT_INTERVAL
    max_pages: int = DEFAULT_MAX_PAGES
    seed_pages: int = DEFAULT_SEED_PAGES
    backoff_max: float = DEFAULT_BACKOFF_MAX
    hearted_interval: float | None = None  # None: as `interval`

    @property
    def hearted_every(self) -> float:
        """Seconds between the re-checks of Hearted listings (`interval` when not set)."""
        return self.interval if self.hearted_interval is None else self.hearted_interval


def _interval(value: Any, key: str = "interval") -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value < MIN_INTERVAL:
        raise ConfigError(
            f"kleinanzeigen.{key}: expected a number of seconds, at least {MIN_INTERVAL:.0f}"
        )
    return float(value)


def _pages(key: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError(
            f"kleinanzeigen.{key}: expected a number of pages, an integer of at least 1"
        )
    return value


def _backoff_max(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value < MIN_BACKOFF_MAX:
        raise ConfigError(
            f"kleinanzeigen.backoff_max: expected a number of seconds, "
            f"at least {MIN_BACKOFF_MAX:.0f}"
        )
    return float(value)


SHIPPING_CHOICES = ("any", "shippable", "pickup_only")


def _shipping(where: str, value: Any) -> Literal["any", "shippable", "pickup_only"]:
    if value == "any":
        return "any"
    if value == "shippable":
        return "shippable"
    if value == "pickup_only":
        return "pickup_only"
    raise ConfigError(
        f"{where}: expected one of {', '.join(SHIPPING_CHOICES)}, got {value!r}"
    )


AD_TYPE_CHOICES = ("any", "offer", "seek")


def _ad_type(where: str, value: Any) -> Literal["any", "offer", "seek"]:
    if value == "any":
        return "any"
    if value == "offer":
        return "offer"
    if value == "seek":
        return "seek"
    raise ConfigError(f"{where}: expected one of {', '.join(AD_TYPE_CHOICES)}, got {value!r}")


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
    include, exclude = parse_include_exclude(
        where, raw, _category_ids,
        describe=lambda both: f"category id(s) {', '.join(map(str, sorted(both)))}",
    )
    return Categories(include=include, exclude=exclude)


def parse_kleinanzeigen(
    raw: Any,
    *,
    default_chat_id: int | str | None,
    admin_chat_id: int | str | None,
    bot_token: str | None,
    require_watches: bool = True,
) -> Config:
    """Validate the `kleinanzeigen:` section of the config. The chats and the token belong to
    the shared `telegram:` section; they are passed in and kept on the returned Config.
    `require_watches=False` accepts an empty list (a Source whose Watches live in the database
    and were all removed)."""
    data = mapping("kleinanzeigen", raw if raw is not None else {})
    check_keys(
        "kleinanzeigen", data,
        {"interval", "hearted_interval", "max_pages", "seed_pages", "backoff_max",
         "searches"},
    )
    interval = _interval(data["interval"]) if "interval" in data else DEFAULT_INTERVAL
    hearted_interval = (
        _interval(data["hearted_interval"], "hearted_interval")
        if data.get("hearted_interval") is not None else None
    )
    max_pages = _pages("max_pages", data["max_pages"]) if "max_pages" in data else DEFAULT_MAX_PAGES
    seed_pages = (
        _pages("seed_pages", data["seed_pages"]) if "seed_pages" in data else DEFAULT_SEED_PAGES
    )
    backoff_max = (
        _backoff_max(data["backoff_max"]) if "backoff_max" in data else DEFAULT_BACKOFF_MAX
    )
    raw_searches = data.get("searches")
    if raw_searches is None and not require_watches:
        raw_searches = []
    if not isinstance(raw_searches, list) or (require_watches and not raw_searches):
        raise ConfigError("kleinanzeigen.searches: at least one search is required")
    searches: list[Search] = []
    names: set[str] = set()
    for i, raw_search in enumerate(raw_searches):
        s = mapping(f"searches[{i}]", raw_search)
        name = s.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"searches[{i}]: 'name' is required")
        where = f"Watch '{name}'"
        if name in names:
            raise ConfigError(f"{where}: duplicate search name")
        names.add(name)
        check_keys(
            where, s,
            {"name", "term", "location", "location_id", "radius_km", "chat_id",
             "private_only", "price_required", "shipping", "ad_type", "backfill", "match", "categories"},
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
        chat = (
            parse_chat_id(f"{where}.chat_id", s["chat_id"]) if s.get("chat_id") is not None
            else (default_chat_id if default_chat_id is not None else admin_chat_id)
        )
        if chat is None:
            raise ConfigError(f"{where}: no 'chat_id', and neither a default chat nor an Admin chat is set")
        searches.append(
            Search(
                name=name,
                term=term.strip(),
                radius_km=int(radius) if radius is not None else None,
                chat_id=chat,
                location=location,
                location_id=location_id,
                private_only=flag(f"{where}.private_only", s.get("private_only", False)),
                price_required=flag(f"{where}.price_required", s.get("price_required", False)),
                shipping=_shipping(f"{where}.shipping", s.get("shipping", "any")),
                ad_type=_ad_type(f"{where}.ad_type", s.get("ad_type", "any")),
                backfill=flag(f"{where}.backfill", s.get("backfill", False)),
                match=parse_match(f"{where}.match", s.get("match")),
                categories=_parse_categories(f"{where}.categories", s.get("categories")),
            )
        )
    return Config(
        tuple(searches), bot_token, admin_chat_id, default_chat_id,
        interval, max_pages, seed_pages, backoff_max, hearted_interval,
    )
