"""The one YAML config: `telegram:` (the shared bot), plus Source sections that are imported
into the state file once (ADR 0002); after that the database is the source of truth."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from ka_crawler.config import Config as KaConfig
from ka_crawler.config import parse_kleinanzeigen
from md_crawler.config import Config as MdConfig
from md_crawler.config import parse_mydealz
from watchconfig import ConfigError, parse_chat_id

from .watchstore import WATCH_KEYS, WatchStore

log = logging.getLogger(__name__)

__all__ = [
    "ConfigError", "TOKEN_ENV", "SourceConfigs", "WatcherConfig", "import_pending", "load_config", "load_sources",
    "parse_config", "parse_source",
]

TOKEN_ENV = "TELEGRAM_BOT_TOKEN"

NEW_LAYOUT = """\
telegram:
  default_chat_id: 123456789
  admin_chat_id: 123456789
# Source sections are optional: they are imported into the database once, on the first start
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
class SourceConfigs:
    """The Source configs a run starts with; a Source that is off, unknown or without Watches
    is None. `ignored_yaml` names the YAML Source sections that were not used because the
    database already holds the Watches (the Admin chat is told once, later). `pending_import`
    is the validated YAML to store once the Telegram setup checked out (`import_pending`)."""

    kleinanzeigen: KaConfig | None = None
    mydealz: MdConfig | None = None
    ignored_yaml: tuple[str, ...] = ()
    pending_import: Mapping[str, Any] | None = None


def _section(where: str, value: Any) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where}: expected a mapping")
    return value


def parse_config(raw: Any, env: Mapping[str, str], *, require_token: bool = True) -> WatcherConfig:
    data = _section("config", raw)
    if "searches" in data:
        raise ConfigError(
            "top-level 'searches:' is the old Kleinanzeigen layout. Move it, and any other "
            "Kleinanzeigen settings, under a 'kleinanzeigen:' section; the new layout is:\n\n"
            + NEW_LAYOUT
        )
    unknown = sorted(set(data) - {"telegram", "kleinanzeigen", "mydealz"})
    if unknown:
        raise ConfigError(f"config: unknown key(s) {', '.join(map(str, unknown))}")
    if "telegram" not in data:
        raise ConfigError(
            "telegram: section is missing (it configures the one bot all Sources share); "
            "the layout is:\n\n" + NEW_LAYOUT
        )
    tg = _section("telegram", data["telegram"])
    unknown = sorted(set(tg) - {"default_chat_id", "admin_chat_id"})
    if unknown:
        raise ConfigError(f"telegram: unknown key(s) {', '.join(map(str, unknown))}")
    default_chat = (
        parse_chat_id("telegram.default_chat_id", tg["default_chat_id"])
        if tg.get("default_chat_id") is not None else None
    )
    admin_chat = (
        parse_chat_id("telegram.admin_chat_id", tg["admin_chat_id"])
        if tg.get("admin_chat_id") is not None else None
    )
    token = env.get(TOKEN_ENV) or None
    if require_token and token is None:
        raise ConfigError(f"environment variable {TOKEN_ENV} is not set")

    sections = {name: data[name] for name in WATCH_KEYS if name in data}
    for name, section in sections.items():
        _section(name, section)
    return WatcherConfig(token, admin_chat, default_chat, sections)


def parse_source(
    config: WatcherConfig, name: str, section: Any, *, require_watches: bool = False
) -> KaConfig | MdConfig:
    """Validate one Source section (`name` is `kleinanzeigen` or `mydealz`): the one parser for
    the config file, the database and the Admin chat. `ConfigError` when it is wrong."""
    if name == "kleinanzeigen":
        return parse_kleinanzeigen(
            section, default_chat_id=config.default_chat_id,
            admin_chat_id=config.admin_chat_id, bot_token=config.bot_token,
            require_watches=require_watches,
        )
    if name == "mydealz":
        return parse_mydealz(
            section, default_chat_id=config.default_chat_id,
            admin_chat_id=config.admin_chat_id, require_watches=require_watches,
        )
    raise ConfigError(f"unknown Source {name!r}")


def _parse_sources(
    config: WatcherConfig, sections: Mapping[str, Any], *, require_watches: bool
) -> SourceConfigs:
    """The Source sections of the file or the database, parsed; a Source without Watches is
    None."""
    ka = md = None
    if "kleinanzeigen" in sections:
        ka = parse_source(config, "kleinanzeigen", sections["kleinanzeigen"],
                          require_watches=require_watches)
    if "mydealz" in sections:
        md = parse_source(config, "mydealz", sections["mydealz"],
                          require_watches=require_watches)
    return SourceConfigs(
        ka if isinstance(ka, KaConfig) and ka.searches else None,
        md if isinstance(md, MdConfig) and md.watches else None,
    )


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
    stored = WatchStore.peek(db_path)
    if stored is not None:
        return _use_database(config, stored)
    parsed = _parse_sources(config, config.sections, require_watches=True)
    if read_only or not config.sections:
        return parsed
    return SourceConfigs(parsed.kleinanzeigen, parsed.mydealz, (), config.sections)


def import_pending(configs: SourceConfigs, db_path: Path) -> None:
    """Store the YAML sections that `load_sources` validated, in one transaction. A no-op when
    nothing is pending."""
    if configs.pending_import is None:
        return
    store = WatchStore(db_path)
    try:
        store.import_sections(configs.pending_import)
    finally:
        store.close()
    log.info("imported the Source section(s) %s of the config file into the database",
             ", ".join(configs.pending_import))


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
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc.strerror}") from exc
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"config file {path} is not valid YAML: {exc}") from exc
    return parse_config(raw, env, require_token=require_token)
