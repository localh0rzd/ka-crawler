"""Validate configured category ids against Kleinanzeigen's category tree."""

from __future__ import annotations

import dataclasses
import logging

from watchconfig import ConfigError

from .client import Blocked, FetchError, KaClient
from .config import Categories, Config
from .models import BASE_URL, Category
from .parser import ParseError, parse_category_tree

log = logging.getLogger(__name__)

TREE_URL = f"{BASE_URL}/s-kategorie-baum.html"


def _label(ids: tuple[int, ...], tree: dict[int, Category]) -> str:
    return ", ".join(f"{tree[cid].name} ({cid})" for cid in ids)


def resolve_search_categories(
    where: str, cats: Categories, tree: dict[int, Category]
) -> Categories:
    """Expand the configured ids into the final id set. The most specific configured id wins:
    a category follows itself if configured, else its configured parent. An included child of
    an excluded parent is an exception, not a whitelist; any other include makes a whitelist."""
    for key, ids in (("include", cats.include), ("exclude", cats.exclude)):
        for cid in ids:
            if cid not in tree:
                raise ConfigError(
                    f"{where}.categories.{key}: unknown category id {cid} "
                    "(see the category ids in the README)"
                )
    include, exclude = set(cats.include), set(cats.exclude)
    configured = include | exclude
    exceptions = {cid for cid in include if tree[cid].parent in exclude}
    whitelist = bool(include - exceptions)
    leaves = {cid for cid in tree if all(c.parent != cid for c in tree.values())}

    def nearest(cid: int) -> int | None:
        if cid in configured:
            return cid
        parent = tree[cid].parent
        return parent if parent in configured else None

    allowed: frozenset[int] | None = None
    denied: frozenset[int] = frozenset()
    if whitelist:
        allowed = frozenset(cid for cid in tree if nearest(cid) in include)
        if not allowed & leaves:
            raise ConfigError(f"{where}: categories.exclude leaves no category in include")
    else:
        denied = frozenset(cid for cid in tree if nearest(cid) in exclude)
        if not leaves - denied:
            raise ConfigError(f"{where}: categories.exclude leaves no category")
    url_id = cats.include[0] if whitelist and len(cats.include) == 1 else None
    return Categories(cats.include, cats.exclude, allowed, denied, url_id)


def fetch_category_tree(client: KaClient) -> dict[int, Category]:
    """Kleinanzeigen's category tree by id. Raises `Blocked` when the page is blocked (the caller
    records it), `ConfigError` when it cannot be fetched or read."""
    try:
        return parse_category_tree(client.get_page(TREE_URL))
    except (FetchError, ParseError) as exc:
        raise ConfigError(f"could not load the category tree: {exc}") from exc


def blocked_message(exc: Blocked) -> str:
    return f"category lookup was blocked by Kleinanzeigen ({exc}); try again later"


def resolve_categories(config: Config, client: KaClient) -> Config:
    """Fetch the category tree once (only if a search uses categories) and expand the ids."""
    if not any(s.categories.include or s.categories.exclude for s in config.searches):
        return config
    try:
        tree = fetch_category_tree(client)
    except Blocked as exc:
        raise ConfigError(blocked_message(exc)) from exc
    resolved = []
    for search in config.searches:
        cats = search.categories
        if not (cats.include or cats.exclude):
            resolved.append(search)
            continue
        final = resolve_search_categories(f"Watch '{search.name}'", cats, tree)
        if cats.include:
            log.info("%s: categories include %s", search.name, _label(cats.include, tree))
        if cats.exclude:
            log.info("%s: categories exclude %s", search.name, _label(cats.exclude, tree))
        if final.allowed is not None:
            mode = "only the included categories"
        elif cats.include:
            mode = "everything except the excluded categories, apart from the included exceptions"
        else:
            mode = "everything except the excluded categories"
        log.info("%s: categories mode: %s", search.name, mode)
        resolved.append(dataclasses.replace(search, categories=final))
    return dataclasses.replace(config, searches=tuple(resolved))
