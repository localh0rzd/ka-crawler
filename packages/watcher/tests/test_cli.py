from __future__ import annotations

from collections.abc import Callable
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


# ---- Watches live in the database ---------------------------------------------------------------

import logging  # noqa: E402

from watcher.watchstore import WatchStore  # noqa: E402

MYDEALZ = (
    "telegram:\n  default_chat_id: 1\nmydealz:\n  watches:\n"
    "    - name: tech\n      match: {any: [sony]}\n"
)


class FakeOrchestrator:
    """Stands in for the real one: records the Sources it was given, runs nothing."""

    started: list[list[str]] = []

    warnings: list[str | None] = []

    def __init__(
        self, sources: list, *, before_prepare: Callable[[], None],
        start_warning: str | None = None, **_: object,
    ) -> None:
        self.names = [s.name for s in sources]
        self.before_prepare = before_prepare
        FakeOrchestrator.warnings.append(start_warning)

    def run(self) -> None:
        self.before_prepare()  # as the real one, after the Telegram check
        FakeOrchestrator.started.append(self.names)


def test_a_start_imports_the_yaml_once_and_later_starts_use_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:T")
    monkeypatch.setattr("watcher.cli.Orchestrator", FakeOrchestrator)
    FakeOrchestrator.started = []
    FakeOrchestrator.warnings = []
    cfg, db = tmp_path / "c.yaml", tmp_path / "s.db"
    cfg.write_text(MYDEALZ, encoding="utf-8")
    assert main(["-c", str(cfg), "--db", str(db)]) == 0
    assert FakeOrchestrator.warnings == [None]  # nothing was ignored on the importing start
    assert WatchStore.peek(db) == {"mydealz": {"watches": [
        {"name": "tech", "match": {"any": ["sony"]}}]}}
    store = WatchStore(db)
    store.set_enabled("mydealz", False)
    store.close()
    with caplog.at_level(logging.WARNING, logger="watcher.config"):
        assert main(["-c", str(cfg), "--db", str(db)]) == 0
    assert FakeOrchestrator.started == [["mydealz"], []]  # off in the database: YAML ignored
    assert "mydealz" in caplog.text
    warning = FakeOrchestrator.warnings[1]  # also told to the Admin chat, once
    assert warning is not None and "mydealz:" in warning and "ignored" in warning


def test_an_invalid_section_on_the_first_start_exits_with_2_and_imports_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:T")
    monkeypatch.setattr("watcher.cli.Orchestrator", FakeOrchestrator)
    cfg, db = tmp_path / "c.yaml", tmp_path / "s.db"
    cfg.write_text("telegram:\n  default_chat_id: 1\nmydealz:\n  interval: 1\n", encoding="utf-8")
    assert main(["-c", str(cfg), "--db", str(db)]) == 2
    assert "mydealz" in capsys.readouterr().err
    assert WatchStore(db).is_empty()


def test_a_start_with_telegram_only_runs_with_no_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:T")
    monkeypatch.setattr("watcher.cli.Orchestrator", FakeOrchestrator)
    FakeOrchestrator.started = []
    cfg = tmp_path / "c.yaml"
    cfg.write_text("telegram:\n  default_chat_id: 1\n", encoding="utf-8")
    assert main(["-c", str(cfg), "--db", str(tmp_path / "s.db")]) == 0
    assert FakeOrchestrator.started == [[]]


def test_a_dry_run_reads_the_watches_from_the_database_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    from md_crawler.testing import FakeMydealz, thread_json

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    site = FakeMydealz()
    site.threads = [thread_json(1, "Sony Kopfhörer"), thread_json(2, "Bose Kopfhörer")]
    cfg, db = tmp_path / "c.yaml", tmp_path / "s.db"
    cfg.write_text("telegram:\n  default_chat_id: 1\n", encoding="utf-8")  # no Source section
    store = WatchStore(db)
    store.import_sections({"mydealz": {"watches": [{"name": "audio", "match": {"any": ["bose"]}}]}})
    store.close()
    before = db.read_bytes()
    assert main(["--once", "-c", str(cfg), "--db", str(db)], transport=site.transport) == 0
    out = capsys.readouterr().out
    assert "[audio] MATCH Bose Kopfhörer" in out and "Sony" not in out
    assert db.read_bytes() == before


def test_a_dry_run_without_a_database_uses_the_yaml_and_creates_no_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    from md_crawler.testing import FakeMydealz, thread_json

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    site = FakeMydealz()
    site.threads = [thread_json(1, "Sony Kopfhörer")]
    cfg, db = tmp_path / "c.yaml", tmp_path / "s.db"
    cfg.write_text(MYDEALZ, encoding="utf-8")
    assert main(["--once", "-c", str(cfg), "--db", str(db)], transport=site.transport) == 0
    assert "[tech] MATCH Sony Kopfhörer" in capsys.readouterr().out
    assert not db.exists()


def test_source_builder_builds_a_source_from_a_stored_section_and_rejects_an_invalid_one():
    from watchconfig import ConfigError

    from watcher.cli import source_builder
    from watcher.config import parse_config
    from watcher.mydealz import MydealzSource

    config = parse_config({"telegram": {"default_chat_id": 5}}, {}, require_token=False)
    build = source_builder(config, None)
    source = build("mydealz", {"interval": 90, "watches": [{"name": "w"}]})
    assert isinstance(source, MydealzSource) and source.name == "mydealz"
    with pytest.raises(ConfigError):
        build("mydealz", {"interval": 1, "watches": [{"name": "w"}]})


def test_source_builder_with_a_database_sees_a_chat_claimed_after_the_start(tmp_path: Path):
    from watchconfig import ConfigError

    from watcher.cli import source_builder
    from watcher.config import parse_config
    from watcher.watchstore import WatchStore

    db = tmp_path / "s.db"
    config = parse_config({}, {}, require_token=False)
    build = source_builder(config, None, db)
    section = {"interval": 90, "watches": [{"name": "w"}]}
    with pytest.raises(ConfigError):  # no chat anywhere yet
        build("mydealz", section)
    with WatchStore(db) as store:
        store.set_chat_setting("admin_chat_id", 4242)  # claimed while the process runs
    source = build("mydealz", section)
    assert [use.chat_id for use in source.chat_uses() if use.target] == [4242]


# ---- no config file ----------------------------------------------------------------------------


class _Chats:
    """What the fake Orchestrator was given as the Admin chat."""

    admin: list[object] = []


class ChatOrchestrator(FakeOrchestrator):
    def __init__(self, sources: list, *, admin_chat_id: object = None, **kw: object) -> None:
        super().__init__(sources, **kw)  # type: ignore[arg-type]
        _Chats.admin.append(admin_chat_id)


def test_a_start_without_a_config_file_uses_the_token_and_the_state_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:T")
    monkeypatch.setattr("watcher.cli.Orchestrator", ChatOrchestrator)
    FakeOrchestrator.started, _Chats.admin = [], []
    db = tmp_path / "s.db"
    with WatchStore(db) as store:
        store.set_chat_setting("admin_chat_id", 42)
        store.import_sections({"mydealz": {"watches": [{"name": "tech"}]}})
    assert main(["-c", str(tmp_path / "none.yaml"), "--db", str(db)]) == 0
    assert FakeOrchestrator.started == [["mydealz"]] and _Chats.admin == [42]


def test_a_start_without_file_and_database_runs_idle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:T")
    monkeypatch.setattr("watcher.cli.Orchestrator", ChatOrchestrator)
    FakeOrchestrator.started, _Chats.admin = [], []
    assert main(["-c", str(tmp_path / "none.yaml"), "--db", str(tmp_path / "s.db")]) == 0
    assert FakeOrchestrator.started == [[]] and _Chats.admin == [None]


def test_the_telegram_keys_are_imported_once_and_later_ignored_with_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:T")
    monkeypatch.setattr("watcher.cli.Orchestrator", ChatOrchestrator)
    FakeOrchestrator.started, FakeOrchestrator.warnings, _Chats.admin = [], [], []
    cfg, db = tmp_path / "c.yaml", tmp_path / "s.db"
    cfg.write_text("telegram:\n  admin_chat_id: 5\n  default_chat_id: 6\n", encoding="utf-8")
    assert main(["-c", str(cfg), "--db", str(db)]) == 0
    assert WatchStore.peek_chats(db) == {"admin_chat_id": 5, "default_chat_id": 6}
    assert FakeOrchestrator.warnings == [None]
    cfg.write_text("telegram:\n  admin_chat_id: 7\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="watcher.config"):
        assert main(["-c", str(cfg), "--db", str(db)]) == 0
    assert _Chats.admin == [5, 5] and "telegram.admin_chat_id" in caplog.text
    warning = FakeOrchestrator.warnings[1]
    assert warning is not None and "telegram.admin_chat_id" in warning and "ignored" in warning
    assert WatchStore.peek_chats(db)["admin_chat_id"] == 5
