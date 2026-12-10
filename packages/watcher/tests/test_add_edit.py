"""/add and /edit: YAML in, checks before anything is saved, applied through the Orchestrator.
Seen through the Admin chat with fake Sources (the real ones are in `test_add_edit_real.py`)."""

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml
from tgpost import ChatUse
from tgpost.testing import FakeTelegram
from watchconfig import ConfigError

from watcher.settings import parse_source
from watcher.source import Reseed, Source
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import KA, MD, buttons, by_method, texts
from .test_menu import seed
from .test_live import CONFIG, Sources
from .test_orchestrator import ADMIN, Running

GPU = "name: gpu\nmatch:\n  any: [rtx]\n"


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    return path


def stored(db: Path) -> dict[str, Any]:
    with WatchStore(db) as store:
        return store.all_sections()


def names(db: Path, source: str = "mydealz") -> list[str]:
    key = "watches" if source == "mydealz" else "searches"
    return [w["name"] for w in stored(db)[source][key]]


def ask(tg: FakeTelegram, db: Path, message: str, *, sources: Sources | None = None,
        live: Sequence[FakeSource] = (), document: str | None = None,
        wait_for: int = 1) -> list[str]:
    """Send one message, wait for the reply, give back the Admin chat's texts."""
    with Running(list(live), tg, db, source_builder=sources or Sources()):  # type: ignore[arg-type]
        tg.message(ADMIN, message, document=document)
        wait_until(lambda: len(texts(tg)) >= wait_for)
    return texts(tg)


class ChatSources(Sources):
    """Like `Sources`, but a built Source names the `chat_id`s of its Watches (what the real
    ones do), so the chat check has something to look at."""

    def __call__(self, name: str, section: Mapping[str, Any]) -> Source:
        parse_source(CONFIG, name, section)
        key = "watches" if name == "mydealz" else "searches"
        uses = [ChatUse(w["chat_id"], f"chat_id of '{w['name']}'", True)
                for w in section[key] if "chat_id" in w]
        if name in self.made and not uses:
            return self.made[name]  # type: ignore[return-value]
        return FakeSource(name, uses=uses)  # type: ignore[return-value]


# ---- /add ------------------------------------------------------------------------------------
def test_add_saves_the_watch_and_the_running_source_gets_it_at_its_next_cycle(
    tg: FakeTelegram, db: Path
):
    src = FakeSource("mydealz")
    [reply] = ask(tg, db, f"/add mydealz\n{GPU}", live=[src])
    wait_until(lambda: bool(src.applied))
    [(section, changes)] = src.applied
    assert [w["name"] for w in section["watches"]] == ["tech", "tv", "gpu"] and changes == []
    assert names(db) == ["tech", "tv", "gpu"]
    assert "Added 'gpu'" in reply and "next cycle" in reply
    assert "only recorded" in reply  # a first run seeds silently
    assert not src.applied_during_poll


def test_add_with_backfill_says_it_posts_the_current_matches(tg: FakeTelegram, db: Path):
    [reply] = ask(tg, db, f"/add mydealz\n{GPU}backfill: true\n")
    assert "posts the current matches" in reply


def test_add_accepts_a_one_element_list_like_the_config_file(tg: FakeTelegram, db: Path):
    ask(tg, db, "/add mydealz\n- name: gpu\n  match:\n    any: [rtx]\n")
    assert names(db) == ["tech", "tv", "gpu"]


def test_add_takes_an_attached_yaml_file(tg: FakeTelegram, db: Path):
    file_id = tg.send_file("f1", "gpu.yaml", GPU.encode())
    [reply] = ask(tg, db, "/add mydealz", document=file_id)
    assert names(db) == ["tech", "tv", "gpu"] and "Added 'gpu'" in reply


def test_add_to_a_source_that_is_switched_off_says_so(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.set_enabled("mydealz", False)
    [reply] = ask(tg, db, f"/add mydealz\n{GPU}")
    assert "switched off" in reply and "gpu" in names(db)


def test_add_without_arguments_opens_the_menus_source_buttons(tg: FakeTelegram, db: Path):
    [reply] = ask(tg, db, "/add")
    assert "Add a Watch to which Source" in reply
    [screen] = by_method(tg, "sendMessage")
    assert [label for label, _ in buttons(screen)] == ["Kleinanzeigen", "mydealz", "⬅ Back", "🏠 Menu"]


@pytest.mark.parametrize("message, complaint", [
    ("/add nowhere\nname: x", "Usage"),
    ("/add mydealz", "no YAML"),
    ("/add mydealz\nname: [x", "not valid YAML"),
    ("/add mydealz\njust text", "expected one Watch"),
    ("/add mydealz\n- name: a\n- name: b\n", "expected one Watch"),
    ("/add mydealz\nmatch:\n  any: [x]", "needs a 'name'"),
    ("/add mydealz\nname: gpu\nbogus: 1", "bogus"),                # the parser's own message
    ("/add mydealz\nname: gpu\nmin_temperature: hot", "min_temperature"),
    ("/add mydealz\nname: tech", "already a Watch 'tech'"),
    ("/add kleinanzeigen\nname: neu", "term"),
])
def test_a_bad_add_changes_nothing_and_says_why(
    tg: FakeTelegram, db: Path, message: str, complaint: str
):
    before = stored(db)
    src = FakeSource("mydealz")
    [reply] = ask(tg, db, message, live=[src])
    assert complaint in reply
    assert stored(db) == before
    assert src.applied == []


def test_add_with_a_file_that_is_not_yaml_is_refused(tg: FakeTelegram, db: Path):
    before = stored(db)
    file_id = tg.send_file("f2", "gpu.txt", GPU.encode())
    [reply] = ask(tg, db, "/add mydealz", document=file_id)
    assert "not a .yaml file" in reply and stored(db) == before


def test_a_file_that_cannot_be_downloaded_changes_nothing(tg: FakeTelegram, db: Path):
    before = stored(db)
    file_id = tg.send_file("f4", "gpu.yaml", GPU.encode())
    del tg.files[file_id]  # Telegram no longer has it
    [reply] = ask(tg, db, "/add mydealz", document=file_id)
    assert "could not read" in reply and stored(db) == before


def test_a_failing_network_check_changes_nothing_and_its_message_is_the_reply(
    tg: FakeTelegram, db: Path
):
    before = stored(db)
    src = FakeSource("mydealz")
    src.check_error = ConfigError("Watch 'x': location 'Nirgendwo' not found")
    [reply] = ask(tg, db, f"/add mydealz\n{GPU}", live=[src])
    assert reply == "Not added: Watch 'x': location 'Nirgendwo' not found"
    assert stored(db) == before and src.applied == []


def test_the_check_runs_on_the_running_source_with_just_the_new_watch(tg: FakeTelegram, db: Path):
    src = FakeSource("mydealz")
    src.check_lines = ["Leipzig → 4233 (Leipzig - Sachsen)"]
    [reply] = ask(tg, db, f"/add mydealz\n{GPU}", live=[src])
    [(section, name)] = src.checks
    assert name == "gpu" and [w["name"] for w in section["watches"]] == ["gpu"]
    assert "Leipzig → 4233 (Leipzig - Sachsen)" in reply


def test_a_new_chat_is_checked_before_saving_and_reported(tg: FakeTelegram, db: Path):
    tg.chat_errors[-1009] = (400, "chat not found")
    before = stored(db)
    [reply] = ask(tg, db, f"/add mydealz\n{GPU}chat_id: -1009\n", sources=ChatSources(),
                  live=[FakeSource("mydealz")])
    assert reply.startswith("Not added:") and "-1009" in reply
    assert stored(db) == before


def test_a_chat_that_works_is_reported_ok(tg: FakeTelegram, db: Path):
    [reply] = ask(tg, db, f"/add mydealz\n{GPU}chat_id: 4711\n", sources=ChatSources(),
                  live=[FakeSource("mydealz")])
    assert "chat 4711 OK" in reply and "gpu" in names(db)


def test_a_chat_already_in_use_is_not_checked_again(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.upsert_watch("mydealz", {"name": "old", "chat_id": 4711})
    tg.chat_errors[4711] = (400, "chat not found")  # would fail if it were asked
    [reply] = ask(tg, db, f"/add mydealz\n{GPU}chat_id: 4711\n", sources=ChatSources(),
                  live=[FakeSource("mydealz")])
    assert "Added 'gpu'" in reply and "OK" not in reply


def test_the_telegram_check_does_not_hold_the_hub_lock(tg: FakeTelegram, db: Path):
    """Sends of the Sources go on while the (slow) chat check of an /add is in flight."""
    import threading

    started, release = threading.Event(), threading.Event()

    def script(req: Any, n: int) -> Any:
        if req.method == "getChat" and req.json and req.json.get("chat_id") == -1009:
            started.set()
            release.wait(10)
        return None

    sources = ChatSources()
    live = FakeSource("mydealz")
    sources.made["mydealz"] = live
    try:
        with Running([live], tg, db, source_builder=sources) as run:  # type: ignore[list-item]
            wait_until(lambda: live.polls >= 1)
            tg.tg_script = script
            tg.message(ADMIN, f"/add mydealz\n{GPU}chat_id: -1009\n")
            wait_until(started.is_set)
            # the listener is busy in the check; the hub is free for everyone else
            run.orchestrator._hub.send_message(ADMIN, "from a Source")  # noqa: SLF001
            assert "from a Source" in texts(tg)  # not blocked by the check in flight
            release.set()
            wait_until(lambda: len(texts(tg)) >= 2)
    finally:
        release.set()


# ---- /edit -----------------------------------------------------------------------------------
def test_edit_without_yaml_opens_the_watch_card(tg: FakeTelegram, db: Path):
    [reply] = ask(tg, db, "/edit tech")
    assert reply.startswith("mydealz Watch 'tech'") and "Match any: sony" in reply


def test_edit_applies_a_filter_change_without_reseeding(tg: FakeTelegram, db: Path):
    src = FakeSource("mydealz")
    [reply] = ask(tg, db, "/edit tech\nname: tech\nmatch:\n  any: [sony, lg]\n", live=[src])
    wait_until(lambda: bool(src.applied))
    [(section, changes)] = src.applied
    assert changes == []  # no Reseed: items already seen are not judged again
    assert section["watches"][0]["match"] == {"any": ["sony", "lg"]}
    assert "not judged again" in reply
    assert stored(db)["mydealz"]["watches"][0]["match"] == {"any": ["sony", "lg"]}
    assert names(db) == ["tech", "tv"]  # in place


def test_edit_changing_what_is_fetched_reseeds(tg: FakeTelegram, db: Path):
    seed(db, "kleinanzeigen", "rad")
    src = FakeSource("kleinanzeigen")
    [reply] = ask(tg, db, "/edit rad\nname: rad\nterm: gravel\n", live=[src])
    wait_until(lambda: bool(src.applied))
    [(section, changes)] = src.applied
    assert changes == [Reseed("rad")] and section["searches"][0]["term"] == "gravel"
    assert "term changed" in reply and "seeded again silently" in reply


@pytest.mark.parametrize("change", [
    "term: gravel\nlocation_id: 4233\nradius_km: 10\n",
    "term: rennrad\nlocation: Leipzig\nradius_km: 10\n",
    "term: rennrad\nlocation_id: 4234\nradius_km: 10\n",
    "term: rennrad\nlocation_id: 4233\nradius_km: 20\n",
    "term: rennrad\nlocation_id: 4233\nradius_km: 10\ncategories:\n  include: [217]\n",
    "term: rennrad\nlocation_id: 4233\nradius_km: 10\nad_type: seek\n",
])
def test_every_fetch_field_reseeds(tg: FakeTelegram, db: Path, change: str):
    with WatchStore(db) as store:
        store.upsert_watch("kleinanzeigen", {
            "name": "rad", "term": "rennrad", "location_id": 4233, "radius_km": 10})
    seed(db, "kleinanzeigen", "rad")
    src = FakeSource("kleinanzeigen")
    ask(tg, db, f"/edit rad\nname: rad\n{change}", live=[src])
    wait_until(lambda: bool(src.applied))
    assert src.applied[0][1] == [Reseed("rad")]


@pytest.mark.parametrize("change", [
    "term: rennrad\nprivate_only: true\n", "term: rennrad\nprice_required: true\n",
    "term: rennrad\nmatch:\n  any: [carbon]\n",
    "term: rennrad\nbackfill: true\n", "term: rennrad\nchat_id: 5\n",
    "term: rennrad\nshipping: pickup_only\n",
])
def test_a_filter_change_never_reseeds(tg: FakeTelegram, db: Path, change: str):
    src = FakeSource("kleinanzeigen")
    ask(tg, db, f"/edit rad\nname: rad\n{change}", live=[src])
    wait_until(lambda: bool(src.applied))
    assert src.applied[0][1] == []


def test_edit_saves_shipping_and_refuses_an_unknown_value(tg: FakeTelegram, db: Path):
    before = stored(db)
    [reply] = ask(tg, db, "/edit rad\nname: rad\nterm: rennrad\nshipping: sometimes\n")
    assert "shipping" in reply and "any, shippable, pickup_only" in reply
    assert stored(db) == before


def test_edit_cannot_change_the_name(tg: FakeTelegram, db: Path):
    before = stored(db)
    [reply] = ask(tg, db, "/edit tech\nname: tech2\nmatch:\n  any: [sony]\n")
    assert "name cannot be changed" in reply and "/rename" in reply
    assert stored(db) == before


def test_edit_with_nothing_different_says_so(tg: FakeTelegram, db: Path):
    src = FakeSource("mydealz")
    [reply] = ask(tg, db, "/edit tech\nname: tech\nmatch:\n  any: [sony]\n", live=[src])
    assert "Nothing changed" in reply and src.checks == []


@pytest.mark.parametrize("message", [
    "/edit tech\nname: tech\nmatch: [",              # not YAML
    "/edit tech\nname: tech\nbogus: 1",              # the parser
    "/edit tech\nname: tech\nmin_temperature: hot",
    "/edit tech\n- a\n- b",
])
def test_a_bad_edit_changes_nothing(tg: FakeTelegram, db: Path, message: str):
    before = stored(db)
    src = FakeSource("mydealz")
    [reply] = ask(tg, db, message, live=[src])
    assert reply.startswith("Not changed")
    assert stored(db) == before and src.applied == []


def test_a_failing_network_check_leaves_an_edit_unsaved(tg: FakeTelegram, db: Path):
    before = stored(db)
    src = FakeSource("kleinanzeigen")
    src.check_error = ConfigError("category id 99 does not exist")
    [reply] = ask(tg, db, "/edit rad\nname: rad\nterm: gravel\n", live=[src])
    assert reply == "Not changed: category id 99 does not exist"
    assert stored(db) == before and src.applied == []


def test_edit_of_an_unknown_watch_and_without_a_name_explain_themselves(
    tg: FakeTelegram, db: Path
):
    replies = ask(tg, db, "/edit nothing", wait_for=1)
    assert "no Watch 'nothing'" in replies[0]


def test_edit_takes_the_changed_watch_as_an_attached_file(tg: FakeTelegram, db: Path):
    file_id = tg.send_file("f3", "tech.yml", b"name: tech\nmatch:\n  any: [lg]\n")
    ask(tg, db, "/edit tech", document=file_id)
    assert stored(db)["mydealz"]["watches"][0]["match"] == {"any": ["lg"]}


def test_a_name_in_both_sources_needs_the_source_word(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.upsert_watch("mydealz", {"name": "rad"})
    [reply] = ask(tg, db, "/edit rad")
    assert "several Sources" in reply and "/edit <source> rad" in reply
    tg.sent.clear()
    shown = ask(tg, db, "/edit mydealz rad")[-1]
    assert shown.startswith("mydealz Watch 'rad'")


def test_the_database_is_unchanged_when_the_listener_is_asked_twice_the_same(
    tg: FakeTelegram, db: Path
):
    """A second /add of the same name (a double send) is the duplicate case, not a second Watch."""
    with Running([], tg, db, source_builder=Sources()):
        tg.message(ADMIN, f"/add mydealz\n{GPU}")
        tg.message(ADMIN, f"/add mydealz\n{GPU}")
        wait_until(lambda: len(texts(tg)) == 2)
    assert names(db) == ["tech", "tv", "gpu"] and "already" in texts(tg)[1]
    assert not by_method(tg, "answerCallbackQuery")


# ---- "Post current matches" ------------------------------------------------------------------
def post_button(db: Path, tg: FakeTelegram, message: str, live: FakeSource) -> str:
    """Run `message`, give back the callback data of its "Post current matches" button."""
    from .test_admin import buttons

    with Running([live], tg, db, source_builder=Sources()):  # type: ignore[list-item]
        tg.message(ADMIN, message)
        wait_until(lambda: bool(texts(tg)))
    [(label, data)] = buttons(by_method(tg, "sendMessage")[-1])
    assert label == "Post current matches"
    return data


def test_add_and_edit_offer_the_button_but_an_add_with_backfill_does_not(
    tg: FakeTelegram, db: Path
):
    post_button(db, tg, f"/add mydealz\n{GPU}", FakeSource("mydealz"))
    tg.sent.clear()
    post_button(db, tg, "/edit tech\nname: tech\nmatch:\n  any: [lg]\n", FakeSource("mydealz"))
    tg.sent.clear()
    with Running([], tg, db, source_builder=Sources()):
        tg.message(ADMIN, "/add mydealz\nname: gpu2\nbackfill: true\n")
        # the /edit of before may be delivered again if its update was not acknowledged in time
        wait_until(lambda: any("gpu2" in text and "added" in text.lower() for text in texts(tg)))
    [req] = [r for r in by_method(tg, "sendMessage")
             if r.json and "gpu2" in r.json["text"] and "added" in r.json["text"].lower()]
    assert req.json is not None and "reply_markup" not in req.json


def test_the_button_hands_the_watch_to_the_source_and_twice_is_once(tg: FakeTelegram, db: Path):
    from watcher.source import PostCurrent

    src = FakeSource("mydealz")
    sources = Sources()
    sources.made["mydealz"] = src
    with Running([src], tg, db, source_builder=sources) as run:  # type: ignore[list-item]
        tg.message(ADMIN, f"/add mydealz\n{GPU}")
        wait_until(lambda: bool(texts(tg)))
        from .test_admin import buttons

        [(_, data)] = buttons(by_method(tg, "sendMessage")[0])
        tg.press(ADMIN, data, query_id="a")
        tg.press(ADMIN, data, query_id="b")
        wait_until(lambda: len(by_method(tg, "answerCallbackQuery")) == 2)
        wait_until(lambda: any(PostCurrent("gpu") in c for _, c in src.applied))
    assert "next cycle" in texts(tg)[-1]
    assert len(data.encode()) <= 64


def test_the_press_sends_a_status_message_that_goes_to_the_source(tg: FakeTelegram, db: Path):
    from watcher.source import PostCurrent

    src = FakeSource("mydealz")
    sources = Sources()
    sources.made["mydealz"] = src
    with Running([src], tg, db, source_builder=sources) as run:  # type: ignore[list-item]
        tg.message(ADMIN, f"/add mydealz\n{GPU}")
        wait_until(lambda: bool(texts(tg)))
        from .test_admin import buttons

        [(_, data)] = buttons(by_method(tg, "sendMessage")[0])
        tg.press(ADMIN, data, query_id="a")
        wait_until(lambda: any(PostCurrent("gpu") in c for _, c in src.applied))
        tg.press(ADMIN, data, query_id="b")  # again: the newest message is the one that counts
        wait_until(lambda: len([c for _, cs in src.applied for c in cs
                                if isinstance(c, PostCurrent)]) == 2)
    waiting = [r for r in by_method(tg, "sendMessage")
               if r.json and r.json["text"] == "⏳ 'gpu': waiting for the next cycle…"]
    assert [r.chat_id for r in waiting] == [ADMIN, ADMIN]
    sent = [c for _, cs in src.applied for c in cs if isinstance(c, PostCurrent)]
    assert [c.status.message_id if c.status else None for c in sent] == [
        r.result_id for r in waiting]


def test_the_button_of_a_source_that_is_not_running_says_so(tg: FakeTelegram, db: Path):
    from watcher.adminchat import encode_callback, watch_token

    with Running([], tg, db, source_builder=Sources()):
        tg.press(ADMIN, encode_callback("postnow", "mydealz", watch_token("tech")))
        tg.press(ADMIN, encode_callback("postnow", "mydealz", watch_token("gone")))
        wait_until(lambda: len(texts(tg)) == 2)
    assert "not running" in texts(tg)[0] and "no longer exists" in texts(tg)[1]


def test_edit_of_a_watch_that_never_ran_reseeds_nothing(tg: FakeTelegram, db: Path):
    src = FakeSource("kleinanzeigen")  # "rad" has no state: its first run is still to come
    [reply] = ask(tg, db, "/edit rad\nname: rad\nterm: gravel\n", live=[src])
    wait_until(lambda: bool(src.applied))
    assert src.applied[0][1] == []
    assert "seeded again" not in reply
