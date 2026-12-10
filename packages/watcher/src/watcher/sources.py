"""The Source registry: everything that differs per Source, in one entry each.

Adding a Source means adding one `SourceSpec` to `SOURCES` (and its module): its name and title,
the key of its section that holds the Watches, the keys of a Watch that make the Source read
something else (a change re-seeds the Watch), its parser, its builder and its state operations.
No other module switches on a Source name.

Layering: `watchstore` and `settings` import this module, so it imports nothing of the watcher
package at load time, and the crawler packages only inside the functions that need them.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import httpx

if TYPE_CHECKING:
    from .settings import Settings
    from .source import Source

# (section, Settings, require_watches) -> the Source's parsed config; ConfigError if wrong
Parser = Callable[["Settings", Any, bool], Any]
# (parsed config, transport, parse: section -> parsed config) -> the Source
Builder = Callable[
    [Any, httpx.BaseTransport | None, Callable[[Mapping[str, Any]], Any]], "Source"
]


@dataclass(frozen=True)
class CardField:
    """One line of a Watch card: `label` shows the value found at `path` in the raw Watch
    (nested keys, e.g. `("match", "price", "min")`). `default` is what an unset field means
    (shown as `<default> (default)`); None means unset reads as "—"."""

    label: str
    path: tuple[str, ...]
    default: str | None = None
    unit: str = ""  # appended to a set value, e.g. " km"
    group: Literal["match"] | None = None  # "match": a line of the Match screen too
    only_set: bool = False  # shown only when set (a non-default choice), not as "—"


@dataclass(frozen=True)
class ValueField:
    """A single value of a Watch that is typed as a reply to a prompt (see `menu.py`). `code` is
    its short name in `callback_data`; `path` where it is stored in the raw Watch; `kind` "text"
    or "number"; `group` the Menu screen it is a button on: "search" and "filters" on the card,
    "match" on the Match screen. A field that is not `required` can be cleared."""

    code: str
    label: str
    path: tuple[str, ...]
    kind: Literal["text", "number"]
    group: Literal["search", "filters", "match"]
    required: bool = False


@dataclass(frozen=True)
class ToggleField:
    """An on/off Watch field: a card button showing ✅/⬜ whose press flips and saves it. `group`
    places it on the card: "filters" or "delivery". An unset field reads as off."""

    code: str
    label: str
    path: tuple[str, ...]
    group: Literal["filters", "delivery"]


@dataclass(frozen=True)
class ChoiceField:
    """A Watch field with one of a few `options` ((stored value, label) in cycling order), shown
    as a card button `<label>: <current option>` whose press moves to the next option (after the
    last, the first) and saves it. Unset means `default`, which must be an option's stored
    value; choosing it again removes the key. `group` places it: "filters" on the card, among the
    toggles, or "match" on the Match screen."""

    code: str
    label: str
    path: tuple[str, ...]
    options: tuple[tuple[str, str], ...]
    default: str
    group: Literal["filters", "match"] = "filters"


@dataclass(frozen=True)
class MultiField:
    """A Watch field holding a subset of `options` ((stored value, label) in display order),
    picked on a screen of its own (`<label> ▸` on the card, group "filters"). Unset means
    `default`; the subset is never empty."""

    code: str
    label: str
    path: tuple[str, ...]
    options: tuple[tuple[str, str], ...]
    default: tuple[str, ...]
    group: Literal["filters"] = "filters"


@dataclass(frozen=True)
class TermField:
    """A Watch field holding a list of terms, shown on a screen of its own: each term a [❌] button,
    [Add] (comma-separated, duplicates ignored) and [Clear all]. `label` names it in full
    ("Match all"), `short` is its button ("All ▸"). `group` is where its button is: "match" (the
    Match screen) or the `code` of the `TermGroup` that holds it. An empty list is removed."""

    code: str
    label: str
    short: str
    path: tuple[str, ...]
    group: str


@dataclass(frozen=True)
class TermGroup:
    """Several `TermField`s behind one `<label> ▸` button of the card (group "filters"), e.g.
    mydealz Groups with an Include and an Exclude list."""

    code: str
    label: str
    fields: tuple[TermField, ...]


@dataclass(frozen=True)
class SettingField:
    """A Source-level setting typed in reply to a prompt on the Settings screen (see `menu.py`).
    `key` is where it is stored in the Source's section (and what the Menu calls it); `default`
    reads the value an unset key means (lazily, from the crawler package); `unit` is appended to
    values ("s", "days") and `unit_word` names it in a prompt ("seconds", "days"). `as_key`: an
    unset setting means the value of the setting with that key (`hearted_interval` is as
    `interval`), so the Menu shows that one's value as the default."""

    code: str
    key: str
    default: Callable[[], float]
    unit: str
    unit_word: str
    as_key: str | None = None

    @property
    def label(self) -> str:
        return self.key


@dataclass(frozen=True)
class LocationField:
    """A Source whose Watches can be limited to a place and a radius around it. The keys of the
    raw Watch: `label_key` holds the chosen place's label, `id_key` its id, `radius_key` the
    radius (one of `radii()`, in km). The Location button on the card asks for a city, the Source
    suggests places, and nationwide removes all three keys."""

    label_key: str
    id_key: str
    radius_key: str
    radii: Callable[[], tuple[int, ...]]  # what the Source accepts (lazily, from the crawler)


@dataclass(frozen=True)
class CategoryField:
    """A Source whose Watches can include and exclude categories by id: `include_path` and
    `exclude_path` are the lists of ids in the raw Watch. The Categories screen lists them with
    names, browses the Source's tree and adds ids."""

    include_path: tuple[str, ...]
    exclude_path: tuple[str, ...]


def _mydealz_default(name: str) -> Callable[[], float]:
    def read() -> float:
        from md_crawler import config

        return float(getattr(config, name))
    return read


def _kleinanzeigen_default(name: str) -> Callable[[], float]:
    def read() -> float:
        from ka_crawler import config

        return float(getattr(config, name))
    return read


def _kleinanzeigen_radii() -> tuple[int, ...]:
    from ka_crawler.config import VALID_RADII

    return VALID_RADII


_BACKFILL = ToggleField("bf", "Backfill", ("backfill",), "delivery")

_MATCH_VALUES = (
    ValueField("rx", "Regex", ("match", "regex"), "text", "match"),
    ValueField("pmin", "Price min", ("match", "price", "min"), "number", "match"),
    ValueField("pmax", "Price max", ("match", "price", "max"), "number", "match"),
)

_MATCH_TERMS = (
    TermField("ma", "Match all", "All", ("match", "all"), "match"),
    TermField("my", "Match any", "Any", ("match", "any"), "match"),
    TermField("mn", "Match none", "None", ("match", "none"), "match"),
)

_SCOPES = (("either", "either"), ("title", "title"), ("description", "description"),
           ("both", "both"))  # where a matcher looks (`watchconfig.MatchIn`), default first

_MATCH_CHOICES = tuple(
    ChoiceField(code, f"{label} in", ("match", "in", key), _SCOPES, "either", "match")
    for code, label, key in (("ia", "All", "all"), ("iy", "Any", "any"),
                             ("in", "None", "none"), ("ir", "Regex", "regex"))
)

_MATCH_FIELDS = (
    CardField("Match all", ("match", "all"), group="match"),
    CardField("Match any", ("match", "any"), group="match"),
    CardField("Match none", ("match", "none"), group="match"),
    CardField("Regex", ("match", "regex"), group="match"),
    *(CardField(field.label, field.path, group="match", only_set=True)
      for field in _MATCH_CHOICES),
    CardField("Price min", ("match", "price", "min"), unit=" €", group="match"),
    CardField("Price max", ("match", "price", "max"), unit=" €", group="match"),
)

_KLEINANZEIGEN_FIELDS = (
    CardField("Term", ("term",)),
    CardField("Location", ("location",)),
    CardField("Radius", ("radius_km",), unit=" km"),
    CardField("Categories include", ("categories", "include")),
    CardField("Categories exclude", ("categories", "exclude")),
    *_MATCH_FIELDS,
    CardField("Private only", ("private_only",), default="no"),
    CardField("Price required", ("price_required",), default="no"),
    CardField("Shipping", ("shipping",), default="any"),
    CardField("Ad type", ("ad_type",), default="any"),
    CardField("Backfill", ("backfill",), default="no"),
)

_MYDEALZ_FIELDS = (
    CardField("Types", ("types",), default="deal, voucher"),
    CardField("Min temperature", ("min_temperature",), unit=" °"),
    *_MATCH_FIELDS,
    CardField("Groups include", ("groups", "include")),
    CardField("Groups exclude", ("groups", "exclude")),
    CardField("Merchants include", ("merchants", "include")),
    CardField("Merchants exclude", ("merchants", "exclude")),
    CardField("Free only", ("free_only",), default="no"),
    CardField("Exclude local", ("exclude_local",), default="no"),
    CardField("Backfill", ("backfill",), default="no"),
)


@dataclass(frozen=True)
class SourceSpec:
    name: str
    title: str  # what the Admin chat calls it
    tag: str  # its short label on Menu buttons (`KA · Rennrad`)
    card_fields: tuple[CardField, ...]  # the lines of a Watch card, in order
    value_fields: tuple[ValueField, ...]  # the single values typed in reply to a prompt
    toggle_fields: tuple[ToggleField, ...]  # the on/off fields
    multi_fields: tuple[MultiField, ...]  # the multi-select fields
    choice_fields: tuple[ChoiceField, ...]  # the cycle-through-the-options fields
    term_fields: tuple[TermField, ...]  # the term lists on the Match screen
    term_groups: tuple[TermGroup, ...]  # the term lists behind a `<label> ▸` button of the card
    # the `code`s of the `value_fields` a new Watch needs besides its name, asked in this order
    # when adding from the Menu (the Source's required fields)
    new_fields: tuple[str, ...]
    settings_fields: tuple[SettingField, ...]  # the Source-level settings (own to each Source)
    watch_key: str  # the key of the Source's section that holds its Watches
    # the keys of a Watch that decide what the Source reads from the site: a change re-seeds
    # the Watch
    fetch_keys: tuple[str, ...]
    parse: Parser
    build: Builder
    # state operations (see `watcher.state`); `forget` and `rename` run inside the caller's
    # transaction, `reseed` opens its own store
    # `forget(db, name, keep_followed)`: with `keep_followed` the Hearted items of the Watch stay
    # followed (removing a Watch); `followed(db, name)` counts the followed Hearted items the
    # Watch posted (`name` None: all of them), 0 when the state file has no tables for them yet
    forget: Callable[[sqlite3.Connection, str, bool], None]
    followed: Callable[[sqlite3.Connection, str | None], int]
    rename: Callable[[sqlite3.Connection, str, str], None]
    reseed: Callable[[Path, str], None]
    # True when the Watch has never been seeded and is not waiting for a silent re-seed: its
    # first run is still to come, so `backfill` decides whether it posts what is online
    first_run_pending: Callable[[sqlite3.Connection, str], bool]
    location: LocationField | None = None  # places and a radius (None: the Source has none)
    categories: CategoryField | None = None  # category ids (None: the Source has none)


def _parse_kleinanzeigen(config: Settings, section: Any, require_watches: bool) -> Any:
    from ka_crawler.config import parse_kleinanzeigen

    return parse_kleinanzeigen(
        section, default_chat_id=config.default_chat_id,
        admin_chat_id=config.admin_chat_id, bot_token=config.bot_token,
        require_watches=require_watches,
    )


def _build_kleinanzeigen(
    parsed: Any, transport: httpx.BaseTransport | None,
    parse: Callable[[Mapping[str, Any]], Any],
) -> Source:
    from .kleinanzeigen import KleinanzeigenSource

    return KleinanzeigenSource(parsed, transport=transport, parse=parse)


def _forget_kleinanzeigen(db: sqlite3.Connection, name: str, keep_followed: bool) -> None:
    from ka_crawler.store import forget_search

    forget_search(db, name, keep_followed=keep_followed)


def _followed_kleinanzeigen(db: sqlite3.Connection, name: str | None) -> int:
    from ka_crawler.store import followed_count

    return followed_count(db, name)


def _rename_kleinanzeigen(db: sqlite3.Connection, old: str, new: str) -> None:
    from ka_crawler.store import rename_search

    rename_search(db, old, new)


def _reseed_kleinanzeigen(db_path: Path, name: str) -> None:
    from ka_crawler.store import Store

    store = Store(db_path)
    try:
        store.reseed(name)
    finally:
        store.close()


def _table_exists(db: sqlite3.Connection, table: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone() is not None


def _first_run_pending(db: sqlite3.Connection, seen: str, quiet: str, column: str, name: str) -> bool:
    """No row in the `seen` table (it is seeded once it has one) and none in the `quiet` table
    (a re-seed is always silent); a table that does not exist yet is empty."""
    for table in (seen, quiet):
        if _table_exists(db, table) and db.execute(
                f"SELECT 1 FROM {table} WHERE {column} = ?", (name,)).fetchone():
            return False
    return True


def _first_run_pending_kleinanzeigen(db: sqlite3.Connection, name: str) -> bool:
    return _first_run_pending(db, "searches", "ka_quiet", "search_name", name)


def _first_run_pending_mydealz(db: sqlite3.Connection, name: str) -> bool:
    return _first_run_pending(db, "md_watches", "md_quiet", "watch_name", name)


def _parse_mydealz(config: Settings, section: Any, require_watches: bool) -> Any:
    from md_crawler.config import parse_mydealz

    return parse_mydealz(
        section, default_chat_id=config.default_chat_id,
        admin_chat_id=config.admin_chat_id, require_watches=require_watches,
    )


def _build_mydealz(
    parsed: Any, transport: httpx.BaseTransport | None,
    parse: Callable[[Mapping[str, Any]], Any],
) -> Source:
    from .mydealz import MydealzSource

    return MydealzSource(parsed, transport=transport, parse=parse)


def _forget_mydealz(db: sqlite3.Connection, name: str, keep_followed: bool) -> None:
    from md_crawler.store import forget_mydealz_watch

    forget_mydealz_watch(db, name, keep_followed=keep_followed)


def _followed_mydealz(db: sqlite3.Connection, name: str | None) -> int:
    from md_crawler.store import followed_count

    return followed_count(db, name)


def _rename_mydealz(db: sqlite3.Connection, old: str, new: str) -> None:
    from md_crawler.store import rename_mydealz_watch

    rename_mydealz_watch(db, old, new)


def _reseed_mydealz(db_path: Path, name: str) -> None:
    from md_crawler.store import Store

    store = Store(db_path)
    try:
        store.reseed(name)
    finally:
        store.close()


# in this order the Sources are built and the Admin chat lists them
SOURCES: dict[str, SourceSpec] = {spec.name: spec for spec in (
    SourceSpec(
        name="kleinanzeigen", title="Kleinanzeigen", tag="KA",
        card_fields=_KLEINANZEIGEN_FIELDS, watch_key="searches",
        fetch_keys=("term", "location", "location_id", "radius_km", "categories", "ad_type"),
        value_fields=(ValueField("term", "Term", ("term",), "text", "search", required=True),
                      *_MATCH_VALUES),
        toggle_fields=(ToggleField("po", "Private only", ("private_only",), "filters"),
                       ToggleField("pr", "Price required", ("price_required",), "filters"),
                       _BACKFILL),
        multi_fields=(),
        choice_fields=(ChoiceField("sh", "Shipping", ("shipping",),
                                   (("any", "any"), ("shippable", "shippable"),
                                    ("pickup_only", "pickup only")), "any"),
                      ChoiceField("at", "Ad type", ("ad_type",),
                                  (("any", "any"), ("offer", "offer"), ("seek", "seek")),
                                  "any"),
                      *_MATCH_CHOICES),
        term_fields=_MATCH_TERMS, term_groups=(),
        parse=_parse_kleinanzeigen, build=_build_kleinanzeigen,
        forget=_forget_kleinanzeigen, followed=_followed_kleinanzeigen, rename=_rename_kleinanzeigen,
        reseed=_reseed_kleinanzeigen, new_fields=("term",),
        settings_fields=(
            SettingField("iv", "interval", _kleinanzeigen_default("DEFAULT_INTERVAL"),
                         "s", "seconds"),
            SettingField("hi", "hearted_interval",
                         _kleinanzeigen_default("DEFAULT_INTERVAL"), "s", "seconds",
                         as_key="interval"),
            SettingField("mp", "max_pages", _kleinanzeigen_default("DEFAULT_MAX_PAGES"),
                         "pages", "pages"),
            SettingField("sp", "seed_pages", _kleinanzeigen_default("DEFAULT_SEED_PAGES"),
                         "pages", "pages"),
            SettingField("bm", "backoff_max", _kleinanzeigen_default("DEFAULT_BACKOFF_MAX"),
                         "s", "seconds")),
        first_run_pending=_first_run_pending_kleinanzeigen,
        location=LocationField("location", "location_id", "radius_km",
                               _kleinanzeigen_radii),
        categories=CategoryField(("categories", "include"), ("categories", "exclude")),
    ),
    SourceSpec(
        # mydealz reads the same pages for every Watch, so no fetch keys
        name="mydealz", title="mydealz", tag="md",
        value_fields=(ValueField("mint", "Min temperature", ("min_temperature",), "number",
                                 "filters"), *_MATCH_VALUES),
        toggle_fields=(ToggleField("fo", "Free only", ("free_only",), "filters"),
                       ToggleField("el", "Exclude local", ("exclude_local",), "filters"),
                       _BACKFILL),
        multi_fields=(MultiField("ty", "Types", ("types",),
                                 (("deal", "Deal"), ("voucher", "Voucher"),
                                  ("discussion", "Discussion")), ("deal", "voucher")),),
        choice_fields=_MATCH_CHOICES,
        term_fields=_MATCH_TERMS,
        term_groups=(
            TermGroup("gr", "Groups", (
                TermField("gi", "Groups include", "Include", ("groups", "include"), "gr"),
                TermField("ge", "Groups exclude", "Exclude", ("groups", "exclude"), "gr"))),
            TermGroup("me", "Merchants", (
                TermField("mi", "Merchants include", "Include", ("merchants", "include"), "me"),
                TermField("mx", "Merchants exclude", "Exclude", ("merchants", "exclude"), "me"))),
        ),
        card_fields=_MYDEALZ_FIELDS, watch_key="watches", fetch_keys=(),
        parse=_parse_mydealz, build=_build_mydealz,
        forget=_forget_mydealz, followed=_followed_mydealz, rename=_rename_mydealz, reseed=_reseed_mydealz,
        new_fields=(), first_run_pending=_first_run_pending_mydealz,
        settings_fields=(
            SettingField("iv", "interval", _mydealz_default("DEFAULT_INTERVAL"), "s", "seconds"),
            SettingField("rc", "recheck_interval", _mydealz_default("DEFAULT_RECHECK_INTERVAL"),
                         "s", "seconds"),
            SettingField("ex", "expired_watch_days",
                         _mydealz_default("DEFAULT_EXPIRED_WATCH_DAYS"), "days", "days")),
    ),
)}


def source_title(source: str) -> str:
    """The Source's title; an unknown name stands for itself."""
    spec = SOURCES.get(source)
    return spec.title if spec else source
