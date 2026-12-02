"""Logging setup that keeps the Telegram bot token out of every log line."""

from __future__ import annotations

import logging
import re
import sys

# Bot API URLs look like https://api.telegram.org/bot<id>:<secret>/<method>
_TOKEN_IN_URL = re.compile(r"/bot\d+:[A-Za-z0-9_-]+")
_QUIET_LOGGERS = ("httpx", "httpcore")  # log full request URLs (with the token) at INFO


def redact(text: str) -> str:
    """Replace the token part of any Telegram Bot API URL in `text`."""
    return _TOKEN_IN_URL.sub("/bot<redacted>", text)


class RedactingFormatter(logging.Formatter):
    """Redacts the finished line, including tracebacks and exception messages."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup_logging() -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    for name in _QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
