from __future__ import annotations

import logging


def test_redact_removes_token_from_urls_and_tracebacks():
    from watcher.logsetup import RedactingFormatter, redact

    assert redact("POST https://api.telegram.org/bot123:AB-c_d/sendMessage x") == (
        "POST https://api.telegram.org/bot<redacted>/sendMessage x"
    )
    try:
        raise RuntimeError("boom https://api.telegram.org/bot123:SECRET/getMe")
    except RuntimeError:
        import sys

        rec = logging.LogRecord("n", logging.ERROR, "f", 1, "failed", None, sys.exc_info())
    assert "SECRET" not in RedactingFormatter("%(message)s").format(rec)
