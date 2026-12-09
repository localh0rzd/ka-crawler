"""/import and /import replace (ticket 08): everything checked first, a summary with Confirm /
Cancel, nothing changes before Confirm, a pending import is single-use and cannot be replaced
by a stale button."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
import yaml
from tgpost.testing import FakeTelegram
from watchconfig import ConfigError

import watcher.commands as commands
from watcher.commands import export_document
from watcher.source import Forget, Reseed
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import KA, MD, buttons, by_method, texts
from .test_live import Sources
from .test_orchestrator import ADMIN, Running
from .test_pause_remove import seed_mydealz, sections, state_rows

FILE = {
    "kleinanzeigen": {"searches": [{"name": "rad", "term": "rennrad"},
                                   {"name": "bike", "term": "mtb"}]},
    "mydealz": {"interval": 120, "watches": [
        {"name": "tech", "match": {"any": ["sony", "lg"]}},  # changed
        {"name": "tv"},  # unchanged
        {"name": "gpu", "match": {"any": ["rtx"]}},  # new
    ]},
}


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    return path


def doc(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=False)


class Chat:
    """One Admin chat conversation inside a running Orchestrator."""

    def __init__(self, tg: FakeTelegram) -> None:
        self.tg = tg
        self.q = 0

    def say(self, text: str) -> str:
        n = len(texts(self.tg))
        self.tg.message(ADMIN, text)
        wait_until(lambda: len(texts(self.tg)) > n)
        return texts(self.tg)[-1]

    def press(self, data: str) -> str:
        n = len(texts(self.tg))
        self.q += 1
        self.tg.press(ADMIN, data, query_id=f"q{self.q}")
        wait_until(lambda: len(texts(self.tg)) > n)
        return texts(self.tg)[-1]

    def buttons(self) -> dict[str, str]:
        sent = [r for r in by_method(self.tg, "sendMessage") if r.json and "reply_markup" in r.json
                and "Confirm" in str(r.json["reply_markup"])]
        return {label: data for label, data in buttons(sent[-1])}


def run(tg: FakeTelegram, db: Path, live: list[FakeSource] | None = None,
        sources: Sources | None = None) -> Running:
    return Running(live or [], tg, db, source_builder=sources or Sources(),  # type: ignore[arg-type]
                   sleep=lambda seconds: time.sleep(min(seconds, 0.001)))  # no send pacing


def mynames(db: Path) -> list[str]:
    return [w["name"] for w in sections(db)["mydealz"]["watches"]]


def test_merge_shows_a_summary_changes_nothing_before_confirm_and_then_applies(
    tg: FakeTelegram, db: Path
):
    before = sections(db)
    with run(tg, db):
        chat = Chat(tg)
        reply = chat.say("/import\n" + doc(FILE))
        assert "Kleinanzeigen: adds 1, changes 0, removes 0" in reply
        assert "mydealz: adds 1, changes 1, removes 0; settings changed" in reply
        assert sections(db) == before  # nothing before Confirm
        done = chat.press(chat.buttons()["Confirm"])
    assert done.startswith("Imported: ")
    after = sections(db)
    assert [w["name"] for w in after["kleinanzeigen"]["searches"]] == ["rad", "bike"]
    assert mynames(db) == ["tech", "tv", "gpu"]
    assert after["mydealz"]["interval"] == 120
    assert after["mydealz"]["watches"][0]["match"] == {"any": ["sony", "lg"]}
    assert by_method(tg, "editMessageText") == [] and by_method(tg, "deleteMessage") == []


def test_merge_leaves_watches_that_are_not_in_the_file_alone(tg: FakeTelegram, db: Path):
    with run(tg, db):
        chat = Chat(tg)
        chat.say("/import\n" + doc({"mydealz": {"watches": [{"name": "gpu"}]}}))
        chat.press(chat.buttons()["Confirm"])
    assert mynames(db) == ["tech", "tv", "gpu"]
    assert [w["name"] for w in sections(db)["kleinanzeigen"]["searches"]] == ["rad"]


def test_replace_removes_the_watches_missing_from_the_file_with_all_their_state(
    tg: FakeTelegram, db: Path
):
    seed_mydealz(db, "tv")
    with run(tg, db):
        chat = Chat(tg)
        reply = chat.say("/import replace\n" + doc({"mydealz": {"watches": [
            {"name": "tech", "match": {"any": ["sony"]}}]}}))
        assert "removes 1" in reply and "- tv" in reply
        assert mynames(db) == ["tech", "tv"]
        chat.press(chat.buttons()["Confirm"])
        wait_until(lambda: mynames(db) == ["tech"])
    assert not any(state_rows(db, "tv")[k] for k in ("watch_row", "md_watches"))
    assert by_method(tg, "editMessageText") == [] and by_method(tg, "deleteMessage") == []


def test_replace_of_a_running_source_removes_between_cycles_and_reseeds_a_fetch_change(
    tg: FakeTelegram, db: Path
):
    src = FakeSource("kleinanzeigen")
    with run(tg, db, [src]):
        wait_until(lambda: src.polls >= 1)
        chat = Chat(tg)
        chat.say("/import replace\n" + doc({"kleinanzeigen": {"searches": [
            {"name": "bike", "term": "mtb"}]}}))
        chat.press(chat.buttons()["Confirm"])
        wait_until(lambda: any(Forget("rad") in c for _, c in src.applied))
    delivered = [c for _, cs in src.applied for c in cs]
    assert Forget("rad") in delivered
    assert not src.applied_during_poll
    assert [w["name"] for w in sections(db)["kleinanzeigen"]["searches"]] == ["bike"]

    # a changed fetch key re-seeds, a changed filter does not
    src2 = FakeSource("kleinanzeigen")
    with run(tg, db, [src2]):
        wait_until(lambda: src2.polls >= 1)
        chat = Chat(FakeTelegram())
        chat.tg = tg
        chat.say("/import\n" + doc({"kleinanzeigen": {"searches": [
            {"name": "bike", "term": "gravel"}]}}))
        chat.press(chat.buttons()["Confirm"])
        wait_until(lambda: any(Reseed("bike") in c for _, c in src2.applied))


def test_one_invalid_watch_rejects_the_whole_import(tg: FakeTelegram, db: Path):
    before = sections(db)
    bad = {"kleinanzeigen": {"searches": [{"name": "ok", "term": "x"}]},
           "mydealz": {"watches": [{"name": "gpu"}, {"name": "broken", "match": "nonsense"}]}}
    with run(tg, db):
        reply = Chat(tg).say("/import\n" + doc(bad))
    assert reply.startswith("Not imported") and "Nothing was changed" in reply
    assert sections(db) == before
    assert not [r for r in by_method(tg, "sendMessage") if r.json and "reply_markup" in r.json]


def test_a_failed_network_check_rejects_the_whole_import_and_only_new_or_changed_are_checked(
    tg: FakeTelegram, db: Path
):
    before = sections(db)
    sources = Sources()
    md = sources.made["mydealz"] = FakeSource("mydealz")
    md.check_error = ConfigError("chat -100 is not reachable")
    with run(tg, db, sources=sources):
        reply = Chat(tg).say("/import\n" + doc(FILE))
    assert "Not imported" in reply and "chat -100 is not reachable" in reply
    assert [name for _, name in md.checks] == ["gpu"]  # stops at the first; tv is not checked
    assert sections(db) == before


@pytest.mark.parametrize("text, hint", [
    ("telegram:\n  default_chat_id: 1\n", "telegram"),
    ("nosuch:\n  watches: []\n", "unknown section"),
    ("- a\n- b\n", "expected Source sections"),
    ("mydealz:\n  watches:\n    - name: a\n    - name: a\n", "twice"),
    ("mydealz: [", "not valid YAML"),
])
def test_files_that_are_not_importable_are_rejected(
    tg: FakeTelegram, db: Path, text: str, hint: str
):
    before = sections(db)
    with run(tg, db):
        reply = Chat(tg).say("/import\n" + text)
    assert reply.startswith("Not imported") and hint in reply
    assert sections(db) == before


def test_an_attached_file_works_and_no_yaml_is_refused(tg: FakeTelegram, db: Path):
    file_id = tg.send_file("f1", "watcher-config.yaml", doc(FILE).encode())
    with run(tg, db):
        chat = Chat(tg)
        assert chat.say("/import") .startswith("Not imported: no YAML")
        tg.message(ADMIN, "/import replace", document=file_id)
        wait_until(lambda: len(texts(tg)) == 2)
    assert "Import (replace)" in texts(tg)[1]


def test_cancel_changes_nothing_and_a_pressed_button_works_once(tg: FakeTelegram, db: Path):
    before = sections(db)
    with run(tg, db):
        chat = Chat(tg)
        chat.say("/import\n" + doc(FILE))
        data = chat.buttons()
        assert "Cancelled" in chat.press(data["Cancel"])
        assert sections(db) == before
        assert "expired or was already handled" in chat.press(data["Confirm"])  # after Cancel
        assert sections(db) == before
        chat.say("/import\n" + doc(FILE))
        data = chat.buttons()
        assert chat.press(data["Confirm"]).startswith("Imported")
        done = sections(db)
        assert "already handled" in chat.press(data["Confirm"])  # the second press
        assert sections(db) == done


def test_a_stale_button_cannot_apply_an_older_import(tg: FakeTelegram, db: Path):
    first = {"mydealz": {"watches": [{"name": "first"}]}}
    second = {"mydealz": {"watches": [{"name": "second"}]}}
    with run(tg, db):
        chat = Chat(tg)
        chat.say("/import\n" + doc(first))
        old = chat.buttons()
        chat.say("/import\n" + doc(second))
        new = chat.buttons()
        assert old["Confirm"] != new["Confirm"]
        assert "expired or was already" in chat.press(old["Confirm"])
        assert mynames(db) == ["tech", "tv"]
        chat.press(new["Confirm"])
    assert mynames(db) == ["tech", "tv", "second"]


def test_a_pending_import_expires(tg: FakeTelegram, db: Path, monkeypatch: Any):
    before = sections(db)
    with run(tg, db):
        chat = Chat(tg)
        chat.say("/import\n" + doc(FILE))
        monkeypatch.setattr(commands, "PENDING_IMPORT_SECONDS", -1.0)
        assert "expired" in chat.press(chat.buttons()["Confirm"])
    assert sections(db) == before


def test_watches_changed_after_the_check_make_confirm_refuse(tg: FakeTelegram, db: Path):
    with run(tg, db):
        chat = Chat(tg)
        chat.say("/import\n" + doc(FILE))
        with WatchStore(db) as store:
            store.upsert_watch("mydealz", {"name": "gpu", "match": {"any": ["rtx"]}})
        before = sections(db)
        assert "changed since" in chat.press(chat.buttons()["Confirm"])
    assert sections(db) == before


def test_export_then_import_is_a_no_op_without_network_checks(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.set_paused("mydealz", "tv", True)
        store.set_settings("mydealz", {"interval": 90})
        before = store.all_sections()
        exported = store.export_sections()
    sources = Sources()
    md = sources.made["mydealz"] = FakeSource("mydealz")
    ka = sources.made["kleinanzeigen"] = FakeSource("kleinanzeigen")
    for mode in ("/import", "/import replace"):
        with run(tg, db, sources=sources):
            reply = Chat(tg).say(f"{mode}\n" + export_document(exported))
        assert "adds 0, changes 0, removes 0" in reply and "Nothing changes" in reply
    assert sections(db) == before
    assert md.checks == [] and ka.checks == []
    assert not [r for r in by_method(tg, "sendMessage") if r.json and "reply_markup" in r.json]


def test_importing_into_a_source_that_is_off_saves_it_and_keeps_it_off(
    tg: FakeTelegram, db: Path
):
    with WatchStore(db) as store:
        store.set_enabled("mydealz", False)
    with run(tg, db):
        chat = Chat(tg)
        chat.say("/import\n" + doc({"mydealz": {"watches": [{"name": "gpu"}]}}))
        done = chat.press(chat.buttons()["Confirm"])
    assert "switched off" in done and "switch it on" in done
    assert mynames(db) == ["tech", "tv", "gpu"]
    with WatchStore(db) as store:
        assert not store.is_enabled("mydealz")


def test_a_source_not_stored_yet_is_created_and_starts(tg: FakeTelegram, tmp_path: Path):
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": KA})
    with run(tg, path):
        chat = Chat(tg)
        chat.say("/import\n" + doc({"mydealz": {"watches": [{"name": "gpu"}]}}))
        chat.press(chat.buttons()["Confirm"])
    assert [w["name"] for w in sections(path)["mydealz"]["watches"]] == ["gpu"]
    with WatchStore(path) as store:
        assert store.is_enabled("mydealz")


def test_export_marks_paused_watches_and_restoring_it_keeps_them_paused(
    tg: FakeTelegram, db: Path, tmp_path: Path
):
    with WatchStore(db) as store:
        store.set_paused("mydealz", "tv", True)
    with run(tg, db):
        tg.message(ADMIN, "/export")
        wait_until(lambda: bool(by_method(tg, "sendDocument")))
    [sent] = by_method(tg, "sendDocument")
    text = sent.files["document"].decode()
    exported = yaml.safe_load(text)
    assert exported["mydealz"]["watches"] == [
        {"name": "tech", "match": {"any": ["sony"]}}, {"name": "tv", "paused": True}]
    fresh = tmp_path / "fresh.db"
    with WatchStore(fresh) as store:
        store.set_enabled("kleinanzeigen", True)  # a state file without any Watch
    tg2 = FakeTelegram()
    with run(tg2, fresh):
        chat = Chat(tg2)
        reply = chat.say("/import\n" + text)
        assert "paused: tv" in reply
        chat.press(chat.buttons()["Confirm"])
    with WatchStore(fresh) as store:
        assert store.paused_names("mydealz") == {"tv"}
        assert [w["name"] for w in store.all_sections()["mydealz"]["watches"]] == ["tech", "tv"]
        assert "paused" not in str(store.all_sections())  # a flag, never part of a Watch


def test_import_can_pause_and_resume_a_stored_watch_and_absent_leaves_it_alone(
    tg: FakeTelegram, db: Path
):
    with WatchStore(db) as store:
        store.set_paused("mydealz", "tv", True)
    with run(tg, db):
        chat = Chat(tg)
        reply = chat.say("/import\n" + doc({"mydealz": {"watches": [{"name": "tv"}]}}))
        assert "Nothing to import" in reply  # no `paused:` key: as it is
        reply = chat.say("/import\n" + doc({"mydealz": {"watches": [
            {"name": "tv", "paused": False}, {"name": "tech", "paused": True,
                                                 "match": {"any": ["sony"]}}]}}))
        assert "changes 2" in reply and "resumed: tv" in reply and "paused: tech" in reply
        chat.press(chat.buttons()["Confirm"])
    with WatchStore(db) as store:
        assert store.paused_names("mydealz") == {"tech"}


def test_a_paused_value_that_is_not_a_boolean_is_refused(tg: FakeTelegram, db: Path):
    before = sections(db)
    with run(tg, db):
        reply = Chat(tg).say("/import\n" + doc({"mydealz": {"watches": [
            {"name": "tv", "paused": "yes"}]}}))
    assert "'paused' must be true or false" in reply and sections(db) == before


def test_an_import_that_fails_half_way_changes_nothing(
    tg: FakeTelegram, db: Path, monkeypatch: pytest.MonkeyPatch
):
    before = sections(db)
    calls = []
    original = WatchStore._upsert

    def failing(self: WatchStore, source: str, watch: Any) -> None:
        calls.append(watch["name"])
        if len(calls) == 2:
            raise sqlite3.OperationalError("disk I/O error")
        original(self, source, watch)

    monkeypatch.setattr(WatchStore, "_upsert", failing)
    with run(tg, db):
        chat = Chat(tg)
        chat.say("/import\n" + doc(FILE))
        reply = chat.press(chat.buttons()["Confirm"])
    assert len(calls) >= 2 and "did not work" in reply and "nothing was changed" in reply
    assert sections(db) == before


def test_confirm_refuses_when_stored_watches_changed_but_the_counts_are_the_same(
    tg: FakeTelegram, db: Path
):
    file = {"mydealz": {"watches": [{"name": "tech", "match": {"any": ["lg"]}},
                                    {"name": "tv"}]}}  # changes tech: 1
    with run(tg, db):
        chat = Chat(tg)
        assert "changes 1" in chat.say("/import\n" + doc(file))
        with WatchStore(db) as store:  # now tv differs instead of tech: 1 change again, another one
            store.upsert_watch("mydealz", {"name": "tech", "match": {"any": ["lg"]}})
            store.upsert_watch("mydealz", {"name": "tv", "match": {"any": ["x"]}})
        file_changed = sections(db)
        reply = chat.press(chat.buttons()["Confirm"])
    assert "changed since" in reply and sections(db) == file_changed


def test_an_ad_type_survives_import_and_export(tg: FakeTelegram, db: Path):
    with run(tg, db):
        chat = Chat(tg)
        chat.say("/import\n" + doc({"kleinanzeigen": {"searches": [
            {"name": "gesuch", "term": "rennrad", "ad_type": "seek"}]}}))
        chat.press(chat.buttons()["Confirm"])
    with WatchStore(db) as store:
        exported = yaml.safe_load(export_document(store.export_sections()))
    watch = next(w for w in exported["kleinanzeigen"]["searches"] if w["name"] == "gesuch")
    assert watch["ad_type"] == "seek"
