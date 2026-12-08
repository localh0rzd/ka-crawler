"""What a run starts with: the bot token (env `TELEGRAM_BOT_TOKEN`), the chats and the Source
sections of the SQLite state file (ADR 0002, 0003). There is no config file: the database is the
source of truth, managed from the Admin chat. Also the one parser of a Source section, used by
the start, the live reloads and the Admin chat commands."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ka_crawler.config import Config as KaConfig
from md_crawler.config import Config as MdConfig
from watchconfig import ConfigError, parse_chat_id

from .sources import SOURCES
from .watchstore import WatchStore

__all__ = [
    "ConfigError", "TOKEN_ENV", "Settings", "SourceConfigs", "load_sources", "parse_source",
    "read_settings", "with_stored_chats",
]

TOKEN_ENV = "TELEGRAM_BOT_TOKEN"


@dataclass(frozen=True)
class Settings:
    """`bot_token` is None only for a dry run without TELEGRAM_BOT_TOKEN. The chats are the
    Admin chat and the default chat as the database has them (None: not set yet)."""

    bot_token: str | None
    admin_chat_id: int | str | None = None
    default_chat_id: int | str | None = None


@dataclass(frozen=True)
class SourceConfigs:
    """The Source configs a run starts with; a Source that is off, unknown or without Watches
    is None."""

    kleinanzeigen: KaConfig | None = None
    mydealz: MdConfig | None = None


def _chat(key: str, value: Any) -> int | str | None:
    return parse_chat_id(key, value) if value is not None else None


def read_settings(env: Mapping[str, str], db_path: Path, *, require_token: bool = True) -> Settings:
    """The token from `env` and the chats from the database, which is only read (the state file
    must not exist before the Telegram setup is checked). `ConfigError` for a missing token."""
    token = env.get(TOKEN_ENV) or None
    if require_token and token is None:
        raise ConfigError(f"environment variable {TOKEN_ENV} is not set")
    return with_stored_chats(Settings(token), db_path)


def with_stored_chats(settings: Settings, db_path: Path) -> Settings:
    """`settings` with the chats as the database has them right now (one it lacks stays as in
    `settings`): what a Source that is built or reloaded later must see, after a chat was claimed."""
    stored = WatchStore.peek_chats(db_path)
    admin = _chat("admin_chat_id", stored.get("admin_chat_id"))
    default = _chat("default_chat_id", stored.get("default_chat_id"))
    return replace(
        settings,
        admin_chat_id=admin if admin is not None else settings.admin_chat_id,
        default_chat_id=default if default is not None else settings.default_chat_id,
    )


def parse_source(
    settings: Settings, name: str, section: Any, *, require_watches: bool = False
) -> KaConfig | MdConfig:
    """Validate one Source section (`name` is a Source of the registry): the one parser for
    the database and the Admin chat. `ConfigError` when it is wrong."""
    spec = SOURCES.get(name)
    if spec is None:
        raise ConfigError(f"unknown Source {name!r}")
    parsed: KaConfig | MdConfig = spec.parse(settings, section, require_watches)
    return parsed


def load_sources(settings: Settings, db_path: Path) -> SourceConfigs:
    """The Source configs for this run, from the enabled sections of the database (read-only,
    nothing is created). A Source without Watches is None."""
    stored = WatchStore.peek(db_path) or {}
    parsed: dict[str, Any] = {}
    for name, spec in SOURCES.items():
        if name in stored:
            config_of = parse_source(settings, name, stored[name])
            if getattr(config_of, spec.watch_key):
                parsed[name] = config_of
    return SourceConfigs(**parsed)
