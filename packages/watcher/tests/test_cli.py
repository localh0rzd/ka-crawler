from __future__ import annotations

from pathlib import Path

import pytest

from watcher.cli import main

CONFIG = """\
telegram:
  default_chat_id: 1
kleinanzeigen:
  searches:
    - name: rad
      term: rennrad
"""


def write(tmp_path: Path) -> Path:
    p = tmp_path / "c.yaml"
    p.write_text(CONFIG, encoding="utf-8")
    return p


def test_source_needs_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:T")
    with pytest.raises(SystemExit) as exc:
        main(["-c", str(write(tmp_path)), "--source", "kleinanzeigen"])
    assert exc.value.code == 2


def test_an_unknown_source_is_a_configuration_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    rc = main(["--once", "--source", "mydealz", "-c", str(write(tmp_path))])
    assert rc == 2
    err = capsys.readouterr().err
    assert "configuration error" in err and "mydealz" in err and "kleinanzeigen" in err


def test_the_old_layout_exits_with_the_new_layout_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:T")
    p = tmp_path / "old.yaml"
    p.write_text("searches:\n  - name: rad\n    term: x\n", encoding="utf-8")
    assert main(["-c", str(p)]) == 2
    assert "kleinanzeigen:" in capsys.readouterr().err


def test_a_dry_run_of_the_mydealz_source_prints_matches_without_telegram(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    from md_crawler.testing import FakeMydealz, thread_json

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    site = FakeMydealz()
    site.threads = [thread_json(1, "Sony Kopfhörer"), thread_json(2, "Philips Rasierer")]
    p = tmp_path / "c.yaml"
    p.write_text(
        "telegram:\n  default_chat_id: 1\nmydealz:\n  watches:\n"
        "    - name: tech\n      match: {any: [sony]}\n",
        encoding="utf-8",
    )
    assert main(["--once", "--source", "mydealz", "-c", str(p)],
                transport=site.transport) == 0
    out = capsys.readouterr().out
    assert "[tech] MATCH Sony Kopfhörer" in out
    assert "Philips" not in out
