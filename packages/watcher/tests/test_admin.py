"""The Admin chat: the listener, the dispatcher and the first commands, seen through a running
Orchestrator and the fake Bot API."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import yaml
from tgpost.testing import FakeTelegram, TgRequest

from watcher.adminchat import MAX_CALLBACK_DATA, encode_callback, watch_token
from watcher.config import parse_config
from watcher.menu import menu_button
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_orchestrator import ADMIN, Running

OTHER = 555
KA = {"searches": [{"name": "rad", "term": "rennrad"}]}
MD = {"interval": 90, "watches": [{"name": "tech", "match": {"any": ["sony"]}}, {"name": "tv"}]}


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    store = WatchStore(path)
    store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    store.close()
    return path


def texts(tg: FakeTelegram, chat: int = ADMIN) -> list[str]:
    return [r.json["text"] for r in tg.sent
            if r.method == "sendMessage" and r.json is not None and r.chat_id == chat]


def by_method(tg: FakeTelegram, method: str) -> list[TgRequest]:
    return [r for r in tg.sent if r.method == method]


def buttons(req: TgRequest) -> list[tuple[str, str]]:
    assert req.json is not None
    return [(b["text"], b["callback_data"])
            for row in req.json["reply_markup"]["inline_keyboard"] for b in row]


def test_help_lists_the_commands(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.message(ADMIN, "/help")
        wait_until(lambda: bool(texts(tg)))
    [text] = texts(tg)
    assert "/list" in text and "/help" in text and "/export" in text


def test_list_answers_with_one_flat_screen_of_every_watch_tagged_by_source(
    tg: FakeTelegram, db: Path
):
    with Running([], tg, db):
        tg.message(ADMIN, "/list")
        wait_until(lambda: bool(by_method(tg, "sendMessage")))
    [screen] = by_method(tg, "sendMessage")
    assert "Kleinanzeigen: 1 Watch" in screen.text and "mydealz: 2 Watches" in screen.text
    assert [label for label, _ in buttons(screen)] == [
        "KA · rad", "md · tech", "md · tv",
        "Switch off Kleinanzeigen", "Switch off mydealz", "⬅ Back", "🏠 Menu"]
    assert all(len(data.encode()) <= MAX_CALLBACK_DATA for _, data in buttons(screen))


def test_list_marks_a_source_that_is_off_and_handles_no_watches(tg: FakeTelegram, tmp_path: Path):
    db = tmp_path / "s.db"
    store = WatchStore(db)
    store.import_sections({"kleinanzeigen": KA})
    store.set_enabled("kleinanzeigen", False)
    store.close()
    with Running([], tg, db):
        tg.message(ADMIN, "/list")
        wait_until(lambda: bool(texts(tg)))
    assert "off" in texts(tg)[0]
    tg.sent.clear()
    empty = tmp_path / "empty.db"
    with Running([], tg, empty):
        tg.message(ADMIN, "/list")
        wait_until(lambda: bool(texts(tg)))
    assert "No Watches" in texts(tg)[0]


def test_edit_as_yaml_shows_the_watch_as_yaml_and_answers_the_query(
    tg: FakeTelegram, db: Path
):
    token = watch_token("tech")
    with Running([], tg, db):
        tg.press(ADMIN, encode_callback("edityaml", "mydealz", token), query_id="q42")
        wait_until(lambda: bool(by_method(tg, "answerCallbackQuery")) and bool(texts(tg)))
    [answer] = by_method(tg, "answerCallbackQuery")
    assert answer.json == {"callback_query_id": "q42"}
    [msg] = by_method(tg, "sendMessage")
    assert msg.json is not None and msg.json["parse_mode"] == "HTML"
    body = msg.json["text"].split("<pre>")[1].split("</pre>")[0]
    assert yaml.safe_load(body) == MD["watches"][0]  # one entry of the config's list


def test_a_button_of_a_vanished_watch_is_answered_not_crashed(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.press(ADMIN, encode_callback("edityaml", "mydealz", watch_token("gone")))
        tg.press(ADMIN, "bogus", query_id="qb")
        wait_until(lambda: len(by_method(tg, "answerCallbackQuery")) == 2)
        wait_until(lambda: len(texts(tg)) == 1)
    assert "no longer" in texts(tg)[0]
    [_, toast] = by_method(tg, "answerCallbackQuery")  # an unknown button is a toast, no message
    assert toast.json == {"callback_query_id": "qb", "text": "This button is no longer valid."}


def test_commands_from_other_chats_are_ignored_silently(
    tg: FakeTelegram, db: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level("DEBUG", logger="watcher.listener")
    with Running([], tg, db):
        tg.message(OTHER, "/list")
        tg.press(OTHER, encode_callback("edityaml", "mydealz", watch_token("tech")))
        tg.message(ADMIN, "/help")  # processed after the two above
        wait_until(lambda: bool(texts(tg)))
    # a stranger is answered once with the neutral reply (it asked for access), not its command
    assert texts(tg, OTHER) == [
        "If you run this bot, the setup code is in its log. Send /claim <code> here."]
    assert by_method(tg, "answerCallbackQuery") == []
    assert "ignored" in caplog.text


def test_an_unknown_command_gets_a_hint_and_plain_text_is_ignored(tg: FakeTelegram, db: Path):
    with Running([], tg, db):
        tg.message(ADMIN, "hello")
        tg.message(ADMIN, "/nope@ka_test_bot some args")
        wait_until(lambda: bool(texts(tg)))
    [text] = texts(tg)
    assert "/nope" in text and "/help" in text


def test_a_command_names_the_bot_and_keeps_multiline_arguments(tg: FakeTelegram, db: Path):
    from watcher.adminchat import Dispatcher

    seen: list[str] = []
    d = Dispatcher()
    d.command("echo", "echo")(lambda ctx, args, msg: seen.append(args))
    d.handle_message(None, {"text": "/echo@my_bot a: 1\nb: 2"})  # type: ignore[arg-type]
    assert seen == ["a: 1\nb: 2"]


def test_no_admin_chat_means_the_listener_only_reads_hearts(tg: FakeTelegram, db: Path):
    from watcher.orchestrator import Orchestrator
    import threading

    stop = threading.Event()
    o = Orchestrator([], token=tg.token, admin_chat_id=None, db_path=db, http=tg.client,
                     stop=stop, listen_poll=0, listen_gap=0.005, error_pause=0.01)
    t = threading.Thread(target=o.run)
    t.start()
    try:
        tg.message(ADMIN, "/help")
        wait_until(lambda: any(q.method == "getUpdates" for q in tg.queries) and tg.last_offset > 100)
    finally:
        stop.set()
        t.join(10)
    assert [r.json["text"] for r in tg.sent if r.json] == [  # only the neutral reply
        "If you run this bot, the setup code is in its log. Send /claim <code> here."]


def test_the_listener_survives_a_telegram_error(tg: FakeTelegram, db: Path):
    failed = 0

    def script(req: TgRequest, n: int) -> httpx.Response | None:
        nonlocal failed
        if req.method == "getUpdates" and failed < 2:
            failed += 1
            return httpx.Response(400, json={"ok": False, "description": "boom"})
        return None

    tg.tg_script = script
    with Running([], tg, db):
        tg.message(ADMIN, "/help")
        wait_until(lambda: bool(texts(tg)))
    assert failed == 2


def test_a_failing_reply_does_not_stop_the_listener(tg: FakeTelegram, db: Path):
    state = {"failed": False}

    def script(req: TgRequest, n: int) -> httpx.Response | None:
        if req.method == "sendMessage" and not state["failed"]:
            state["failed"] = True
            return httpx.Response(400, json={"ok": False, "description": "bad"})
        return None

    tg.tg_script = script
    with Running([], tg, db):
        tg.message(ADMIN, "/help")
        wait_until(lambda: state["failed"])
        tg.message(ADMIN, "/help")
        wait_until(lambda: bool(texts(tg)))


def test_commands_are_answered_while_a_source_is_in_a_long_poll(tg: FakeTelegram, db: Path):
    slow = FakeSource("slow", interval=3600)  # one poll, then idle for an hour
    with Running([slow], tg, db):
        wait_until(lambda: slow.polls == 1)
        tg.message(ADMIN, "/help")
        wait_until(lambda: bool(texts(tg)))  # does not wait for the Source's next cycle


def test_one_warning_in_the_admin_chat_when_yaml_sections_were_ignored(tg: FakeTelegram, db: Path):
    with Running([], tg, db, start_warning="config.yaml still has a mydealz: section"):
        wait_until(lambda: bool(texts(tg)))
    assert texts(tg) == ["config.yaml still has a mydealz: section"]


def test_callback_data_stays_within_telegrams_limit_for_any_watch_name():
    name = "ä" * 200 + " 🚲 very long name"
    data = menu_button("wc", "kleinanzeigen", watch_token(name))
    assert len(data.encode()) <= MAX_CALLBACK_DATA
    assert watch_token(name) == watch_token(name) != watch_token("other")
    with pytest.raises(ValueError, match="64"):
        encode_callback("m", "x" * 64)


# ---- /export ---------------------------------------------------------------------------------


def test_export_sends_one_yaml_file_that_parses_back_to_the_same_sections(
    tg: FakeTelegram, db: Path
):
    store = WatchStore(db)
    store.set_settings("mydealz", {"interval": 45, "recheck_interval": 600})
    store.close()
    with Running([], tg, db):
        tg.message(ADMIN, "/export")
        wait_until(lambda: bool(by_method(tg, "sendDocument")))
    [doc] = by_method(tg, "sendDocument")
    assert doc.chat_id == str(ADMIN)
    exported = yaml.safe_load(doc.files["document"])
    expected = WatchStore(db).enabled_sections()
    assert exported == expected
    assert expected["mydealz"]["interval"] == 45
    # ... and the config parser accepts it unchanged, giving equal Watches and settings
    from watcher.config import load_sources

    cfg = parse_config({"telegram": {"default_chat_id": 1}, **exported}, {"TELEGRAM_BOT_TOKEN": "1:T"})
    again = load_sources(cfg, db.parent / "elsewhere.db", read_only=True)
    stored = load_sources(parse_config({"telegram": {"default_chat_id": 1}}, {"TELEGRAM_BOT_TOKEN": "1:T"}), db)
    assert again.mydealz == stored.mydealz and again.kleinanzeigen == stored.kleinanzeigen


def test_export_includes_a_source_that_is_switched_off(tg: FakeTelegram, db: Path):
    store = WatchStore(db)
    store.set_enabled("mydealz", False)
    store.close()
    with Running([], tg, db):
        tg.message(ADMIN, "/export")
        wait_until(lambda: bool(by_method(tg, "sendDocument")))
    [doc] = by_method(tg, "sendDocument")
    text = doc.files["document"].decode()
    assert set(yaml.safe_load(text)) == {"kleinanzeigen", "mydealz"}
    assert "mydealz" in doc.fields["caption"] and "off" in doc.fields["caption"]


def test_export_without_any_watches_says_so(tg: FakeTelegram, tmp_path: Path):
    with Running([], tg, tmp_path / "e.db"):
        tg.message(ADMIN, "/export")
        wait_until(lambda: bool(texts(tg)))
    assert "Nothing to export" in texts(tg)[0] and not by_method(tg, "sendDocument")
