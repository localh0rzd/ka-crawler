"""Adding a Watch from the Menu (spec decision 13): Source buttons, reply prompts for the name and
the required fields, the Watch stored paused, and [▶ Start] for a paused Watch that has not run."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from ka_crawler.store import Store as KaStore
from md_crawler.store import Store as MdStore
from watchconfig import ConfigError
from tgpost.testing import FakeTelegram, TgRequest

from watcher.adminchat import watch_token
from watcher.menu import menu_button
from watcher.source import Reseed
from watcher.testing import FakeSource, wait_until
from watcher.watchstore import WatchStore

from .test_admin import by_method
from .test_live import Sources
from .test_menu import KA, MD, data_of, edits, labels
from .test_menu_prompts import deleted, prompt_id, sent, stored
from .test_orchestrator import ADMIN, Running

CARD_ID = 8000


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    with WatchStore(path) as store:
        store.import_sections({"kleinanzeigen": KA, "mydealz": MD})
    return path


def running(tg: FakeTelegram, db: Path, *live: FakeSource, **kwargs: Any) -> Running:
    return Running(list(live), tg, db, source_builder=Sources(), **kwargs)


def names(db: Path, source: str) -> list[str]:
    with WatchStore(db) as store:
        return [w["name"] for w in store.watches(source)]


def choose_source(tg: FakeTelegram, title: str) -> TgRequest:
    """Press [Add Watch] on Home, then the Source: the name prompt that is sent."""
    tg.press(ADMIN, menu_button("add"), query_id="a", message_id=CARD_ID)
    wait_until(lambda: len(edits(tg)) == 1)
    tg.press(ADMIN, data_of(edits(tg)[0], title), query_id="s", message_id=CARD_ID)
    wait_until(lambda: len(sent(tg)) == 1)
    return sent(tg)[0]


def test_a_mydealz_watch_is_added_with_just_a_name_and_stored_paused(tg: FakeTelegram, db: Path):
    src = FakeSource("mydealz")
    with running(tg, db, src):
        wait_until(lambda: src.polls >= 1)
        prompt = choose_source(tg, "mydealz")
        assert "name for the new mydealz Watch" in prompt.text and labels(prompt) == ["Cancel"]
        reply = tg.message(ADMIN, "Kopfhörer", reply_to=prompt_id(prompt))
        wait_until(lambda: len(sent(tg)) == 2)
        wait_until(lambda: len(src.applied) == 1)
    assert stored(db, "mydealz", "Kopfhörer") == {"name": "Kopfhörer"}
    with WatchStore(db) as store:
        assert store.paused_names("mydealz") == {"Kopfhörer"}
    fresh = sent(tg)[1]
    assert fresh.text.startswith("Added 'Kopfhörer'. Paused until you start it.")
    assert "mydealz Watch 'Kopfhörer' ⏸ paused" in fresh.text
    assert "▶ Start" in labels(fresh) and "Resume" not in labels(fresh)
    assert set(deleted(tg)) == {prompt_id(prompt), CARD_ID, reply}
    [(section, _)] = src.applied  # the running Source is not given the paused Watch
    assert "Kopfhörer" not in [w["name"] for w in section["watches"]]


def test_a_kleinanzeigen_watch_asks_for_the_name_then_the_term(tg: FakeTelegram, db: Path):
    with running(tg, db):
        first = choose_source(tg, "Kleinanzeigen")
        name_reply = tg.message(ADMIN, "Gravel", reply_to=prompt_id(first))
        wait_until(lambda: len(sent(tg)) == 2)
        second = sent(tg)[1]
        assert "term for 'Gravel'" in second.text and labels(second) == ["Cancel"]
        assert "Gravel" not in names(db, "kleinanzeigen")  # not stored before the term
        term_reply = tg.message(ADMIN, "gravelbike", reply_to=prompt_id(second))
        wait_until(lambda: len(sent(tg)) == 3)
    assert stored(db, "kleinanzeigen", "Gravel") == {"name": "Gravel", "term": "gravelbike"}
    final = sent(tg)[2]
    assert final.text.startswith("Added 'Gravel'. Paused until you start it.")
    assert "Term: gravelbike" in final.text
    assert set(deleted(tg)) == {prompt_id(first), prompt_id(second), CARD_ID, name_reply,
                                term_reply}


def test_a_duplicate_name_is_refused_with_a_fresh_prompt(tg: FakeTelegram, db: Path):
    with running(tg, db):
        prompt = choose_source(tg, "mydealz")
        tg.message(ADMIN, "tv", reply_to=prompt_id(prompt))  # taken in mydealz
        wait_until(lambda: len(sent(tg)) == 2)
        retry = sent(tg)[1]
        assert retry.text.startswith("Not added: there is already a Watch 'tv' in mydealz.")
        assert "name for the new mydealz Watch" in retry.text
        tg.message(ADMIN, "rad", reply_to=prompt_id(retry))  # another Source's name is fine
        wait_until(lambda: len(sent(tg)) == 3)
    assert prompt_id(prompt) in deleted(tg)
    assert names(db, "mydealz").count("tv") == 1 and "rad" in names(db, "mydealz")


def test_a_term_the_source_refuses_saves_nothing_and_asks_again(tg: FakeTelegram, db: Path):
    with running(tg, db):
        first = choose_source(tg, "Kleinanzeigen")
        tg.message(ADMIN, "Gravel", reply_to=prompt_id(first))
        wait_until(lambda: len(sent(tg)) == 2)
        tg.message(ADMIN, "   ", reply_to=prompt_id(sent(tg)[1]))
        wait_until(lambda: len(sent(tg)) == 3)
    assert sent(tg)[2].text.startswith("Not added: Term cannot be empty.")
    assert "Gravel" not in names(db, "kleinanzeigen")


def test_add_without_arguments_and_with_a_source_use_the_same_flow_as_the_button(
    tg: FakeTelegram, db: Path
):
    with running(tg, db):
        tg.message(ADMIN, "/add")
        wait_until(lambda: len(sent(tg)) == 1)
        assert labels(sent(tg)[0]) == ["Kleinanzeigen", "mydealz", "⬅ Back", "🏠 Menu"]
        tg.message(ADMIN, "/add mydealz\nname: gpu\n")
        wait_until(lambda: len(sent(tg)) == 2)
    assert "Added 'gpu'" in sent(tg)[1].text
    with WatchStore(db) as store:
        assert "gpu" not in store.paused_names("mydealz")  # the YAML path is unchanged


# ---- starting ------------------------------------------------------------------------------------
def paused_watch_card(tg: FakeTelegram, source: str, name: str) -> TgRequest:
    tg.press(ADMIN, menu_button("wc", source, watch_token(name)), query_id="c", message_id=CARD_ID)
    wait_until(lambda: len(edits(tg)) == 1)
    return edits(tg)[0]


def pause(db: Path, source: str, name: str) -> None:
    with WatchStore(db) as store:
        store.set_paused(source, name, True)


def test_start_asks_to_post_or_stay_silent_and_posting_sets_backfill_and_resumes(
    tg: FakeTelegram, db: Path
):
    pause(db, "mydealz", "tv")
    src = FakeSource("mydealz")
    with running(tg, db, src):
        wait_until(lambda: src.polls >= 1)
        card = paused_watch_card(tg, "mydealz", "tv")
        assert "▶ Start" in labels(card) and "Resume" not in labels(card)
        tg.press(ADMIN, data_of(card, "▶ Start"), query_id="st", message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 2)
        choice = edits(tg)[1]
        assert {"Post current matches", "Start silently", "⬅ Back"} <= set(labels(choice))
        tg.press(ADMIN, data_of(choice, "Post current matches"), query_id="go",
                 message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 3)
        wait_until(lambda: any("tv" in [w["name"] for w in s["watches"]] for s, _ in src.applied))
    assert stored(db, "mydealz", "tv")["backfill"] is True
    with WatchStore(db) as store:
        assert store.paused_names("mydealz") == set()
    done = edits(tg)[2]
    assert "first run posts the matches that are online now" in done.text
    assert "Pause" in labels(done) and "▶ Start" not in labels(done)
    assert not any(isinstance(c, Reseed) for _, changes in src.applied for c in changes)


def test_start_silently_resumes_with_backfill_off(tg: FakeTelegram, db: Path):
    with WatchStore(db) as store:
        store.upsert_watch("mydealz", {"name": "tv", "backfill": True})
        store.set_paused("mydealz", "tv", True)
    with running(tg, db):
        card = paused_watch_card(tg, "mydealz", "tv")
        tg.press(ADMIN, data_of(card, "▶ Start"), query_id="st", message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 2)
        tg.press(ADMIN, data_of(edits(tg)[1], "Start silently"), query_id="go",
                 message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 3)
    assert "backfill" not in stored(db, "mydealz", "tv")
    with WatchStore(db) as store:
        assert store.paused_names("mydealz") == set()
    assert "only records what is online now" in edits(tg)[2].text


def test_a_paused_watch_that_was_seeded_shows_resume_not_start(tg: FakeTelegram, db: Path):
    pause(db, "mydealz", "tv")
    pause(db, "kleinanzeigen", "bare")
    with closing(MdStore(db)) as md, closing(KaStore(db)) as ka:
        md.mark_seeded("tv")
        ka.mark_seeded("bare")
    with running(tg, db):
        md_card = paused_watch_card(tg, "mydealz", "tv")
        tg.press(ADMIN, menu_button("wc", "kleinanzeigen", watch_token("bare")), query_id="c2",
                 message_id=CARD_ID)
        wait_until(lambda: len(edits(tg)) == 2)
    for card in (md_card, edits(tg)[1]):
        assert "Resume" in labels(card) and "▶ Start" not in labels(card)


def test_a_watch_waiting_for_a_silent_reseed_resumes_without_asking(tg: FakeTelegram, db: Path):
    pause(db, "mydealz", "tv")
    with closing(MdStore(db)) as md:
        md.mark_seeded("tv")
        md.reseed("tv")  # seeded before, a change made it seed again, silently
    with running(tg, db):
        card = paused_watch_card(tg, "mydealz", "tv")
    assert "Resume" in labels(card) and "▶ Start" not in labels(card)


def test_the_start_screen_of_a_running_watch_is_refused_with_a_toast(tg: FakeTelegram, db: Path):
    with running(tg, db):
        tg.press(ADMIN, menu_button("st", "mydealz", watch_token("tv")), query_id="x",
                 message_id=CARD_ID)
        wait_until(lambda: bool(by_method(tg, "answerCallbackQuery")))
    assert not edits(tg)


def test_changing_a_fetch_key_of_a_watch_that_never_ran_keeps_start_and_reseeds_nothing(
    tg: FakeTelegram, db: Path
):
    pause(db, "kleinanzeigen", "bare")  # added from the Menu, not started yet
    src = FakeSource("kleinanzeigen")
    with running(tg, db, src):
        wait_until(lambda: src.polls >= 1)
        card = paused_watch_card(tg, "kleinanzeigen", "bare")
        tg.press(ADMIN, data_of(card, "Term"), query_id="f", message_id=CARD_ID)
        wait_until(lambda: len(sent(tg)) == 1)
        tg.message(ADMIN, "fixie", reply_to=prompt_id(sent(tg)[0]))
        wait_until(lambda: len(sent(tg)) == 2)
        wait_until(lambda: bool(src.applied))
    fresh = sent(tg)[1]
    assert stored(db, "kleinanzeigen", "bare")["term"] == "fixie"
    assert "▶ Start" in labels(fresh) and "Resume" not in labels(fresh)
    assert "seeded again" not in fresh.text and "Start it for this" in fresh.text
    assert not any(isinstance(c, Reseed) for _, changes in src.applied for c in changes)
    with closing(KaStore(db)) as ka:
        assert ka._db.execute("SELECT count(*) FROM ka_quiet").fetchone()[0] == 0  # noqa: SLF001


class PickySources(Sources):
    """The parser of these Sources dislikes the name 'bad'."""

    def __call__(self, name: str, section: Any) -> Any:
        for key in ("searches", "watches"):
            if any(w.get("name") == "bad" for w in section.get(key, [])):
                raise ConfigError("Watch 'bad': that name is not allowed")
        return super().__call__(name, section)


def test_a_name_the_parser_refuses_is_asked_again_at_the_name_step(tg: FakeTelegram, db: Path):
    with Running([], tg, db, source_builder=PickySources()):
        first = choose_source(tg, "Kleinanzeigen")
        tg.message(ADMIN, "bad", reply_to=prompt_id(first))
        wait_until(lambda: len(sent(tg)) == 2)
    retry = sent(tg)[1]
    assert retry.text.startswith("Not added: Watch 'bad': that name is not allowed")
    assert "name for the new Kleinanzeigen Watch" in retry.text  # the name again, not the term
    assert "bad" not in names(db, "kleinanzeigen")
