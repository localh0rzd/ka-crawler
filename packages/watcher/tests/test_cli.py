from __future__ import annotations

from pathlib import Path

import pytest

from watcher.cli import main
from watcher.watchstore import WatchStore

KA = {"searches": [{"name": "rad", "term": "rennrad"}]}
MD = {"watches": [{"name": "tech", "match": {"any": ["sony"]}}]}


def seed(db: Path, sections: dict, *, default_chat: int | None = 1, admin_chat: int | None = None):
    """A state file as the Admin chat leaves it: Source sections and the chats."""
    with WatchStore(db) as store:
        if default_chat is not None:
            store.set_chat_setting("default_chat_id", default_chat)
        if admin_chat is not None:
            store.set_chat_setting("admin_chat_id", admin_chat)
        if sections:
            store.import_sections(sections)


def test_source_needs_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:T")
    with pytest.raises(SystemExit) as exc:
        main(["--db", str(tmp_path / "s.db"), "--source", "kleinanzeigen"])
    assert exc.value.code == 2


def test_there_is_no_config_option(tmp_path: Path):
    with pytest.raises(SystemExit) as exc:
        main(["-c", str(tmp_path / "c.yaml")])
    assert exc.value.code == 2


def test_a_start_without_a_token_is_a_configuration_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert main(["--db", str(tmp_path / "s.db")]) == 2
    assert "TELEGRAM_BOT_TOKEN" in capsys.readouterr().err


def test_an_unknown_source_is_a_configuration_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    db = tmp_path / "s.db"
    seed(db, {"kleinanzeigen": KA})
    rc = main(["--once", "--source", "mydealz", "--db", str(db)])
    assert rc == 2
    err = capsys.readouterr().err
    assert "configuration error" in err and "mydealz" in err and "kleinanzeigen" in err


def test_a_dry_run_of_the_mydealz_source_prints_matches_without_telegram(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    from md_crawler.testing import FakeMydealz, thread_json

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    site = FakeMydealz()
    site.threads = [thread_json(1, "Sony Kopfhörer"), thread_json(2, "Philips Rasierer")]
    db = tmp_path / "s.db"
    seed(db, {"mydealz": MD})
    assert main(["--once", "--source", "mydealz", "--db", str(db)], transport=site.transport) == 0
    out = capsys.readouterr().out
    assert "[tech] MATCH Sony Kopfhörer" in out
    assert "Philips" not in out


def test_a_dry_run_reads_the_database_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    from md_crawler.testing import FakeMydealz, thread_json

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    site = FakeMydealz()
    site.threads = [thread_json(1, "Sony Kopfhörer"), thread_json(2, "Bose Kopfhörer")]
    db = tmp_path / "s.db"
    seed(db, {"mydealz": {"watches": [{"name": "audio", "match": {"any": ["bose"]}}]}})
    before = db.read_bytes()
    assert main(["--once", "--db", str(db)], transport=site.transport) == 0
    out = capsys.readouterr().out
    assert "[audio] MATCH Bose Kopfhörer" in out and "Sony" not in out
    assert db.read_bytes() == before


def test_a_dry_run_without_a_database_says_so_and_creates_no_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    db = tmp_path / "s.db"
    assert main(["--once", "--db", str(db)]) == 2
    err = capsys.readouterr().err
    assert "no Watches" in err and str(db) in err
    assert not db.exists()


def test_a_dry_run_of_a_database_without_watches_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    db = tmp_path / "s.db"
    seed(db, {})  # only a chat
    assert main(["--once", "--db", str(db)]) == 2
    assert "no Watches" in capsys.readouterr().err


# ---- the start ---------------------------------------------------------------------------------


class FakeOrchestrator:
    """Stands in for the real one: records the Sources and the Admin chat it was given."""

    started: list[list[str]] = []
    admin: list[object] = []

    def __init__(self, sources: list, *, admin_chat_id: object = None, **_: object) -> None:
        self.names = [s.name for s in sources]
        FakeOrchestrator.admin.append(admin_chat_id)

    def run(self) -> None:
        FakeOrchestrator.started.append(self.names)


def test_a_start_uses_the_token_and_the_state_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:T")
    monkeypatch.setattr("watcher.cli.Orchestrator", FakeOrchestrator)
    FakeOrchestrator.started, FakeOrchestrator.admin = [], []
    db = tmp_path / "s.db"
    seed(db, {"mydealz": {"watches": [{"name": "tech"}]}}, admin_chat=42)
    assert main(["--db", str(db)]) == 0
    assert FakeOrchestrator.started == [["mydealz"]] and FakeOrchestrator.admin == [42]


def test_a_source_that_is_off_in_the_database_does_not_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:T")
    monkeypatch.setattr("watcher.cli.Orchestrator", FakeOrchestrator)
    FakeOrchestrator.started, FakeOrchestrator.admin = [], []
    db = tmp_path / "s.db"
    seed(db, {"mydealz": MD, "kleinanzeigen": KA})
    with WatchStore(db) as store:
        store.set_enabled("mydealz", False)
    assert main(["--db", str(db)]) == 0
    assert FakeOrchestrator.started == [["kleinanzeigen"]]


def test_a_start_without_a_state_file_runs_idle_and_creates_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:T")
    monkeypatch.setattr("watcher.cli.Orchestrator", FakeOrchestrator)
    FakeOrchestrator.started, FakeOrchestrator.admin = [], []
    db = tmp_path / "s.db"
    assert main(["--db", str(db)]) == 0
    assert FakeOrchestrator.started == [[]] and FakeOrchestrator.admin == [None]
    assert not db.exists()  # the fake Orchestrator never opens it; the cli only reads


def test_an_invalid_section_in_the_database_exits_with_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:T")
    monkeypatch.setattr("watcher.cli.Orchestrator", FakeOrchestrator)
    db = tmp_path / "s.db"
    seed(db, {"mydealz": {"interval": 1, "watches": [{"name": "w"}]}})
    assert main(["--db", str(db)]) == 2
    assert "mydealz" in capsys.readouterr().err


def test_source_builder_builds_a_source_from_a_stored_section_and_rejects_an_invalid_one():
    from watchconfig import ConfigError

    from watcher.cli import source_builder
    from watcher.mydealz import MydealzSource
    from watcher.settings import Settings

    build = source_builder(Settings(None, default_chat_id=5), None)
    source = build("mydealz", {"interval": 90, "watches": [{"name": "w"}]})
    assert isinstance(source, MydealzSource) and source.name == "mydealz"
    with pytest.raises(ConfigError):
        build("mydealz", {"interval": 1, "watches": [{"name": "w"}]})


def test_source_builder_with_a_database_sees_a_chat_claimed_after_the_start(tmp_path: Path):
    from watchconfig import ConfigError

    from watcher.cli import source_builder
    from watcher.settings import Settings

    db = tmp_path / "s.db"
    build = source_builder(Settings(None), None, db)
    section = {"interval": 90, "watches": [{"name": "w"}]}
    with pytest.raises(ConfigError):  # no chat anywhere yet
        build("mydealz", section)
    with WatchStore(db) as store:
        store.set_chat_setting("admin_chat_id", 4242)  # claimed while the process runs
    source = build("mydealz", section)
    assert [use.chat_id for use in source.chat_uses() if use.target] == [4242]
