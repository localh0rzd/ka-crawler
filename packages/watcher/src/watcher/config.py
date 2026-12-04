"""The one YAML config: `telegram:` (the shared bot) and one section per Source."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from ka_crawler.config import Config as KaConfig
from ka_crawler.config import parse_kleinanzeigen
from md_crawler.config import Config as MdConfig
from md_crawler.config import parse_mydealz
from watchconfig import ConfigError, parse_chat_id

__all__ = ["ConfigError", "TOKEN_ENV", "WatcherConfig", "load_config", "parse_config"]

TOKEN_ENV = "TELEGRAM_BOT_TOKEN"

NEW_LAYOUT = """\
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
    """`bot_token` is None only for a dry run without TELEGRAM_BOT_TOKEN. Each Source section
    that is absent is None; at least one is present."""

    bot_token: str | None
    admin_chat_id: int | str | None
    default_chat_id: int | str | None
    kleinanzeigen: KaConfig | None
    mydealz: MdConfig | None = None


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

    ka: KaConfig | None = None
    if "kleinanzeigen" in data:
        ka = parse_kleinanzeigen(
            data["kleinanzeigen"],
            default_chat_id=default_chat, admin_chat_id=admin_chat, bot_token=token,
        )
    md: MdConfig | None = None
    if "mydealz" in data:
        md = parse_mydealz(
            data["mydealz"], default_chat_id=default_chat, admin_chat_id=admin_chat
        )
    if ka is None and md is None:
        raise ConfigError(
            "no Source is configured: add at least one Source section "
            "(kleinanzeigen: or mydealz:); "
            "the layout is:\n\n" + NEW_LAYOUT
        )
    return WatcherConfig(token, admin_chat, default_chat, ka, md)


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
