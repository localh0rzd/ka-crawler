"""The optional YAML config: `telegram:` (the Admin chat and the default chat) and Source
sections are imported into the state file once (ADR 0002, 0003); after that the database is the
source of truth. Without a file the process starts from `TELEGRAM_BOT_TOKEN` and the database."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml
from ka_crawler.config import Config as KaConfig
from md_crawler.config import Config as MdConfig
from watchconfig import ConfigError, parse_chat_id

from .sources import SOURCES
from .watchstore import CHAT_KEYS, WatchStore

log = logging.getLogger(__name__)

__all__ = [
    "ChatSettings", "ConfigError", "TOKEN_ENV", "SourceConfigs", "WatcherConfig", "import_pending", "load_config", "load_sources",
    "parse_config", "parse_source",
]

TOKEN_ENV = "TELEGRAM_BOT_TOKEN"

NEW_LAYOUT = """\
# the whole file is optional; telegram: and the Source sections are imported into the database once
telegram:
  default_chat_id: 123456789
  admin_chat_id: 123456789
kleinanzeigen:
  searches:
    - name: rennrad-leipzig
      term: rennrad
      ...
mydealz:
  interval: 120
  watches:
    - name: kopfhoerer
      match:
        any: [sony, bose]"""


@dataclass(frozen=True)
class WatcherConfig:
    """`bot_token` is None only for a dry run without TELEGRAM_BOT_TOKEN. `sections` are the
    Source sections found in the file, not yet validated: see `load_sources`."""

    bot_token: str | None
    admin_chat_id: int | str | None
    default_chat_id: int | str | None
    sections: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ChatSettings:
    """The chats a run starts with: the Admin chat and the default chat, from the database or,
    when it has none yet, from the file. `pending_import` is what the file adds, stored once the
    Telegram setup checked out (`import_pending`); `ignored` names the file keys that were not
    used because the database already has that chat (`telegram.admin_chat_id`, ...)."""

    admin_chat_id: int | str | None = None
    default_chat_id: int | str | None = None
    pending_import: Mapping[str, int | str] = field(default_factory=dict)
    ignored: tuple[str, ...] = ()


@dataclass(frozen=True)
class SourceConfigs:
    """The Source configs a run starts with; a Source that is off, unknown or without Watches
    is None. `ignored_yaml` names the YAML Source sections that were not used because the
    database already holds the Watches (the Admin chat is told once, later). `pending_import`
    is the validated YAML to store once the Telegram setup checked out (`import_pending`).
    `chats` is the Admin chat and default chat of this run (see `with_chats`)."""

    kleinanzeigen: KaConfig | None = None
    mydealz: MdConfig | None = None
    ignored_yaml: tuple[str, ...] = ()
    pending_import: Mapping[str, Any] | None = None
    chats: ChatSettings = field(default_factory=ChatSettings)


def _section(where: str, value: Any) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where}: expected a mapping")
    return value


def _chat(key: str, value: Any) -> int | str | None:
    """The one parse path of a chat id (file and database; the same `ConfigError` messages)."""
    return parse_chat_id(f"telegram.{key}", value) if value is not None else None


def parse_config(raw: Any, env: Mapping[str, str], *, require_token: bool = True) -> WatcherConfig:
    data = _section("config", raw)
    if "searches" in data:
        raise ConfigError(
            "top-level 'searches:' is the old Kleinanzeigen layout. Move it, and any other "
            "Kleinanzeigen settings, under a 'kleinanzeigen:' section; the new layout is:\n\n"
            + NEW_LAYOUT
        )
    unknown = sorted(set(data) - {"telegram", *SOURCES})
    if unknown:
        raise ConfigError(f"config: unknown key(s) {', '.join(map(str, unknown))}")
    tg = _section("telegram", data.get("telegram"))
    unknown = sorted(set(tg) - {"default_chat_id", "admin_chat_id"})
    if unknown:
        raise ConfigError(f"telegram: unknown key(s) {', '.join(map(str, unknown))}")
    default_chat = _chat("default_chat_id", tg.get("default_chat_id"))
    admin_chat = _chat("admin_chat_id", tg.get("admin_chat_id"))
    token = env.get(TOKEN_ENV) or None
    if require_token and token is None:
        raise ConfigError(f"environment variable {TOKEN_ENV} is not set")

    sections = {name: data[name] for name in SOURCES if name in data}
    for name, section in sections.items():
        _section(name, section)
    return WatcherConfig(token, admin_chat, default_chat, sections)


def with_chats(config: WatcherConfig, chats: ChatSettings) -> WatcherConfig:
    """`config` with the Admin chat and default chat of this run (those of the database)."""
    return replace(config, admin_chat_id=chats.admin_chat_id, default_chat_id=chats.default_chat_id)


def with_stored_chats(config: WatcherConfig, db_path: Path) -> WatcherConfig:
    """`config` with the chats as the database has them right now (one it lacks stays as in
    `config`): what a Source that is built or reloaded later must see, after a chat was claimed."""
    stored = WatchStore.peek_chats(db_path)
    admin = _chat("admin_chat_id", stored.get("admin_chat_id"))
    default = _chat("default_chat_id", stored.get("default_chat_id"))
    return replace(
        config,
        admin_chat_id=admin if admin is not None else config.admin_chat_id,
        default_chat_id=default if default is not None else config.default_chat_id,
    )


def resolve_chats(config: WatcherConfig, db_path: Path, *, read_only: bool = False) -> ChatSettings:
    """The Admin chat and default chat for this run. The database wins; a chat it does not have
    yet comes from the file and is imported once (`import_pending`; never in a dry run). A file
    key whose chat the database already has is ignored, with a warning."""
    stored = WatchStore.peek_chats(db_path)
    chosen: dict[str, int | str | None] = {}
    pending: dict[str, int | str] = {}
    ignored: list[str] = []
    for key in CHAT_KEYS:
        in_file = getattr(config, key)
        in_db = _chat(key, stored.get(key))
        chosen[key] = in_db if in_db is not None else in_file
        if in_db is not None and in_file is not None:
            ignored.append(f"telegram.{key}")
        elif in_db is None and in_file is not None and not read_only:
            pending[key] = in_file
    if ignored:
        log.warning(
            "ignored %s of the config file: the chats live in the database now (they were "
            "imported on an earlier start). Remove them from the file.", ", ".join(ignored))
    return ChatSettings(chosen["admin_chat_id"], chosen["default_chat_id"], pending, tuple(ignored))


def parse_source(
    config: WatcherConfig, name: str, section: Any, *, require_watches: bool = False
) -> KaConfig | MdConfig:
    """Validate one Source section (`name` is a Source of the registry): the one parser for
    the config file, the database and the Admin chat. `ConfigError` when it is wrong."""
    spec = SOURCES.get(name)
    if spec is None:
        raise ConfigError(f"unknown Source {name!r}")
    parsed: KaConfig | MdConfig = spec.parse(config, section, require_watches)
    return parsed


def _parse_sources(
    config: WatcherConfig, sections: Mapping[str, Any], *, require_watches: bool
) -> SourceConfigs:
    """The Source sections of the file or the database, parsed; a Source without Watches is
    None."""
    parsed: dict[str, Any] = {}
    for name, spec in SOURCES.items():
        if name in sections:
            config_of = parse_source(config, name, sections[name],
                                     require_watches=require_watches)
            if getattr(config_of, spec.watch_key):
                parsed[name] = config_of
    return SourceConfigs(**parsed)


def load_sources(
    config: WatcherConfig, db_path: Path, *, read_only: bool = False
) -> SourceConfigs:
    """The Source configs for this run. Reads the database without creating or writing it
    (the state file must not exist before the Telegram setup is checked). When it has no
    Watches and no Source settings, the YAML sections are validated (a config error stops the
    start) and come back as `pending_import`; the caller stores them with `import_pending`.
    Afterwards the database is used and YAML sections are ignored, with a warning.

    `read_only` (a dry run) never imports: without Watches in the database it simply uses the
    YAML sections."""
    chats = resolve_chats(config, db_path, read_only=read_only)
    config = with_chats(config, chats)
    stored = WatchStore.peek(db_path)
    if stored is not None:
        return replace(_use_database(config, stored), chats=chats)
    parsed = _parse_sources(config, config.sections, require_watches=True)
    if read_only or not config.sections:
        return replace(parsed, chats=chats)
    return SourceConfigs(parsed.kleinanzeigen, parsed.mydealz, (), config.sections, chats)


def import_pending(configs: SourceConfigs, db_path: Path) -> None:
    """Store the YAML sections and the chats that `load_sources` validated: the sections in one
    transaction, the chats in another. A no-op when nothing is pending."""
    if configs.pending_import is None and not configs.chats.pending_import:
        return
    store = WatchStore(db_path)
    try:
        if configs.pending_import is not None:
            store.import_sections(configs.pending_import)
        store.import_chats(configs.chats.pending_import)
    finally:
        store.close()
    if configs.pending_import is not None:
        log.info("imported the Source section(s) %s of the config file into the database",
                 ", ".join(configs.pending_import))
    if configs.chats.pending_import:
        log.info("imported %s of the config file into the database",
                 ", ".join(f"telegram.{key}" for key in configs.chats.pending_import))


def _use_database(config: WatcherConfig, stored: Mapping[str, Any]) -> SourceConfigs:
    ignored = tuple(config.sections)
    if ignored:
        log.warning(
            "ignored the Source section(s) %s of the config file: the Watches live in the "
            "database now (they were imported on an earlier start). Remove them from the file.",
            ", ".join(ignored),
        )
    parsed = _parse_sources(config, stored, require_watches=False)
    return SourceConfigs(parsed.kleinanzeigen, parsed.mydealz, ignored)


def load_config(path: Path, env: Mapping[str, str], *, require_token: bool = True) -> WatcherConfig:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:  # the file is optional (ADR 0003)
        log.info("no config file %s: starting from %s and the state file", path, TOKEN_ENV)
        return parse_config(None, env, require_token=require_token)
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc.strerror}") from exc
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"config file {path} is not valid YAML: {exc}") from exc
    return parse_config(raw, env, require_token=require_token)
