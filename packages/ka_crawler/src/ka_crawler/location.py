"""Resolve city names to Kleinanzeigen location IDs."""

from __future__ import annotations

import dataclasses
import logging
from urllib.parse import quote

from watchconfig import ConfigError

from .client import Blocked, FetchError, KaClient
from .config import Config
from .models import BASE_URL

log = logging.getLogger(__name__)


def suggest_locations(client: KaClient, query: str) -> list[tuple[int, str]]:
    """Kleinanzeigen's suggestions (id, label) for a city name, best first; empty when it knows
    none. Raises `Blocked` / `FetchError` when the lookup fails."""
    data = client.get_json(f"{BASE_URL}/s-ort-empfehlungen.json?query={quote(query)}")
    return [
        (int(key[1:]), label)
        for key, label in (data.items() if isinstance(data, dict) else [])
        if isinstance(label, str) and key.startswith("_") and key[1:].isdigit() and key != "_0"
    ]


def resolve_locations(config: Config, client: KaClient) -> Config:
    resolved = []
    for search in config.searches:
        if search.location_id is not None:
            resolved.append(search)
            continue
        if search.location is None:
            log.info("%s: no location, searching all of Germany", search.name)
            resolved.append(search)
            continue
        try:
            suggestions = suggest_locations(client, search.location)
        except Blocked as exc:
            raise ConfigError(
                f"Watch '{search.name}': location lookup for '{search.location}' was blocked "
                f"by Kleinanzeigen ({exc}); try again later"
            ) from exc
        except FetchError as exc:
            raise ConfigError(
                f"Watch '{search.name}': could not look up location '{search.location}': {exc}"
            ) from exc
        if not suggestions:
            raise ConfigError(
                f"Watch '{search.name}': location '{search.location}' not found"
            )
        loc_id, label = suggestions[0]
        log.info("%s: %s → %s (%s)", search.name, search.location, loc_id, label)
        resolved.append(
            dataclasses.replace(search, location_id=loc_id, location_label=label)
        )
    return dataclasses.replace(config, searches=tuple(resolved))
