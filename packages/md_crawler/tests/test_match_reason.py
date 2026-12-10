"""The Match reason on mydealz Posts: the last line of the caption, what the Thread's title plus
full description hit in its Watch's Match rule (never the list rules); kept current by the
re-check; per Watch on the Hearted copy; printed by a dry run."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from tgpost import CAPTION_LIMIT, Poster, copy_key
from tgpost.testing import FakeClock, FakeTelegram
from watchconfig import MatchRule

from md_crawler.config import Config, Watch
from md_crawler.cycle import run_cycle
from md_crawler.posting import SOURCE, post_key
from md_crawler.store import Store
from md_crawler.testing import CHAT, FakeMydealz, thread_json

from .test_hearted_copy import HEARTED, heart, recheck as copy_recheck
from .test_recheck import EXPIRED, HOUR, Wall, after, body, caption, post_threads, recheck

RULE = MatchRule(all=("unbenutzt",), any=("OVP", "originalverpackt"),
                 regex=re.compile(r"\b(52|54) ?cm\b", re.IGNORECASE))
DESCRIPTION = "<p>Unbenutzt, ovp und Originalverpackt, Rahmen 54 cm</p>"
LINE = "🎯 Treffer: unbenutzt · OVP · originalverpackt · „54 cm“"


def cfg_of(*watches: Watch) -> Config:
    return Config(watches, recheck_interval=HOUR, admin_chat_id=99)


def watch(name: str = "all", match: MatchRule | None = None, chat: int = CHAT, **rules: object) -> Watch:
    return Watch(name, chat, match or MatchRule(), True, **rules)  # type: ignore[arg-type]


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "state.db")


@pytest.fixture
def wall() -> Wall:
    return Wall()


def test_a_thread_matching_any_and_regex_terms_is_posted_with_the_match_reason_after_the_link(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.descriptions["1"] = DESCRIPTION
    post_threads(site, store, poster, cfg_of(watch(match=RULE)), 1, heart=False)
    text = tg.sent[0].media[0]["caption"]
    assert text.endswith(f"/deals/deal-1-1\n{LINE}")


def test_only_the_text_part_of_the_match_rule_is_shown_not_the_list_rules(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    site.descriptions["1"] = "<p>ovp</p>"
    rule = MatchRule(any=("ovp",), none=("defekt",))
    cfg = cfg_of(watch(match=rule, min_temperature=10.0))
    post_threads(site, store, poster, cfg, 1, heart=False)
    assert tg.sent[0].media[0]["caption"].endswith("/deals/deal-1-1\n🎯 Treffer: ovp")


def test_the_title_is_read_too(site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram):
    post_threads(site, store, poster, cfg_of(watch(match=MatchRule(any=("ovp",)))), 1,
                 heart=False, title="Kopfhörer OVP")
    assert tg.sent[0].media[0]["caption"].endswith("\n🎯 Treffer: ovp")


def test_a_watch_with_only_list_rules_posts_no_match_reason(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    post_threads(site, store, poster, cfg_of(watch(min_temperature=10.0)), 1, heart=False)
    assert tg.sent[0].media[0]["caption"].endswith("/deals/deal-1-1")


def test_the_expired_marker_and_the_match_reason_near_the_limit_keep_the_base_caption(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    many = tuple(f"begriff{i:02d}" for i in range(40))
    site.descriptions["1"] = "<p>" + " ".join(many) + "</p>"
    cfg = cfg_of(watch(match=MatchRule(any=many)))
    post_threads(site, store, poster, cfg, 1, title="T" * 780)
    first = tg.sent[0].media[0]["caption"]
    n = len(tg.sent)
    site.threads[0]["isExpired"] = True
    recheck(site, store, poster, cfg, wall)
    edit = after(tg, n)[0]
    text = caption(edit)
    base = text.partition("\n🎯 ")[0]
    assert text.startswith(f"{EXPIRED}\n" + "T" * 780) and len(text) <= CAPTION_LIMIT
    assert base.splitlines()[-1].endswith("/deals/deal-1-1")
    assert text.endswith("…") and len(first) <= CAPTION_LIMIT
    assert base.splitlines()[-1] == first.partition("\n🎯 ")[0].splitlines()[-1]  # link whole


def test_a_rechecked_thread_whose_description_changed_gets_the_recomputed_line_edited_in(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = cfg_of(watch(match=MatchRule(any=("ovp", "neu"))))
    site.descriptions["1"] = "<p>ovp</p>"
    post_threads(site, store, poster, cfg, 1)
    assert tg.sent[0].media[0]["caption"].endswith("\n🎯 Treffer: ovp")
    n = len(tg.sent)
    site.descriptions["1"] = "<p>ovp und neu</p>"
    recheck(site, store, poster, cfg, wall)
    [edit, *rest] = after(tg, n)
    assert caption(edit).endswith("/deals/deal-1-1\n🎯 Treffer: ovp · neu")
    assert all("reply_parameters" not in (r.json or {}) for r in rest)


def test_a_match_reason_only_change_sends_no_change_notice(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = cfg_of(watch(match=MatchRule(any=("ovp", "neu"))))
    site.descriptions["1"] = "<p>ovp</p>"
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    site.descriptions["1"] = "<p>ovp neu</p>"
    recheck(site, store, poster, cfg, wall)
    assert [r.method for r in after(tg, n)] == ["editMessageCaption", "editMessageText"]


def test_a_post_of_a_removed_watch_keeps_the_match_reason_it_shows(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    site.descriptions["1"] = DESCRIPTION
    post_threads(site, store, poster, cfg_of(watch(match=RULE)), 1)
    n = len(tg.sent)
    site.threads[0]["title"] = "Neuer Titel"
    recheck(site, store, poster, cfg_of(watch("other", chat=CHAT + 1)), wall)
    [edit, *_] = after(tg, n)
    assert caption(edit).startswith("Neuer Titel") and caption(edit).endswith(f"\n{LINE}")


def test_a_dry_run_prints_the_match_reason_with_each_match(site: FakeMydealz, store: Store):
    site.threads = [thread_json(1, "Treffer"), thread_json(2, "Nichts")]
    site.descriptions["1"] = DESCRIPTION
    site.descriptions["2"] = "<p>Rahmen 54 cm</p>"
    printed: list[str] = []
    run_cycle(cfg_of(watch(match=MatchRule(any=("ovp", "treffer")))), Store(":memory:"),
              site.client, poster=None, dry_run=True, out=printed.append, sleep=FakeClock().sleep)
    assert "  🎯 Treffer: ovp · treffer" in printed
    assert sum("🎯" in line for line in printed) == 1
    quiet: list[str] = []
    run_cycle(cfg_of(watch()), Store(":memory:"), site.client, poster=None, dry_run=True,
              out=quiet.append, sleep=FakeClock().sleep)
    assert quiet and not any("🎯" in line for line in quiet)


# ---- the Hearted copy ----------------------------------------------------------------------
def duo(site: FakeMydealz, store: Store, poster: Poster, wall: Wall) -> Config:
    cfg = cfg_of(watch("rad", MatchRule(any=("ovp", "x1"))),
                 watch("bike", MatchRule(any=("neu",), regex=re.compile(r"\d+ ?cm")), chat=CHAT + 1))
    site.descriptions["1"] = "<p>ovp neu 54 cm</p>"
    post_threads(site, store, poster, cfg, 1, heart=False)
    heart(poster, store, "1", "rad")
    heart(poster, store, "1", "bike")
    copy_recheck(site, store, poster, cfg, wall)
    return cfg


def copy_caption(poster: Poster) -> str:
    return poster.store.messages(copy_key(SOURCE, "1", HEARTED))[0].text or ""


def test_a_copy_from_two_watches_shows_a_line_per_watch(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    duo(site, store, poster, wall)
    assert copy_caption(poster).endswith("/deals/deal-1-1\n🎯 bike: neu · „54 cm“\n🎯 rad: ovp")


def test_a_copy_from_one_watch_shows_the_plain_match_reason(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    cfg = cfg_of(watch(match=RULE))
    site.descriptions["1"] = DESCRIPTION
    post_threads(site, store, poster, cfg, 1, heart=False)
    heart(poster, store, "1")
    copy_recheck(site, store, poster, cfg, wall)
    assert copy_caption(poster).endswith(f"/deals/deal-1-1\n{LINE}")


def test_a_watch_the_thread_no_longer_matches_loses_its_line_and_no_notice_is_sent(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = duo(site, store, poster, wall)
    n = len(tg.sent)
    wall.advance(2 * HOUR)
    site.descriptions["1"] = "<p>nur neu, 54 cm</p>"  # rad (ovp, x1) no longer matches
    copy_recheck(site, store, poster, cfg, wall)
    assert copy_caption(poster).endswith("\n🎯 bike: neu · „54 cm“")
    assert "🎯 rad" not in copy_caption(poster)
    assert not [r for r in after(tg, n) if r.json and "reply_parameters" in r.json]
    wall.advance(2 * HOUR)
    site.descriptions["1"] = "<p>nichts</p>"
    copy_recheck(site, store, poster, cfg, wall)
    assert "🎯" not in copy_caption(poster)


def test_a_watch_with_an_empty_match_rule_adds_no_line_to_the_copy(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    cfg = cfg_of(watch("rad", MatchRule(any=("ovp",))), watch("bike", chat=CHAT + 1))
    site.descriptions["1"] = "<p>ovp</p>"
    post_threads(site, store, poster, cfg, 1, heart=False)
    heart(poster, store, "1", "rad")
    heart(poster, store, "1", "bike")
    copy_recheck(site, store, poster, cfg, wall)
    assert copy_caption(poster).endswith("/deals/deal-1-1\n🎯 rad: ovp")


def test_many_watches_near_the_limit_shorten_the_lines_never_the_base(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    terms = tuple(f"begriff{i:02d}" for i in range(12))
    cfg = cfg_of(*(watch(f"watch{i}", MatchRule(any=terms), chat=CHAT + i) for i in range(8)))
    site.descriptions["1"] = "<p>" + " ".join(terms) + "</p>"
    post_threads(site, store, poster, cfg, 1, heart=False, title="T" * 700)
    heart(poster, store, "1", "watch0")
    copy_recheck(site, store, poster, cfg, wall)
    text = copy_caption(poster)
    base, _, reason = text.partition("\n🎯 ")
    assert len(text) <= CAPTION_LIMIT and text.startswith("T" * 700)
    assert base.splitlines()[-1].endswith("/deals/deal-1-1")
    assert reason.startswith("watch0: begriff00") and reason.endswith("…")


# ---- review fixes ----------------------------------------------------------------------------
def test_a_removed_watch_keeps_its_line_on_the_hearted_copy(
    site: FakeMydealz, store: Store, poster: Poster, wall: Wall
):
    cfg = duo(site, store, poster, wall)
    assert copy_caption(poster).endswith("\n🎯 bike: neu · „54 cm“\n🎯 rad: ovp")
    wall.advance(2 * HOUR)
    site.threads[0]["title"] = "Neuer Titel"
    only_bike = cfg_of(cfg.watches[1])
    copy_recheck(site, store, poster, only_bike, wall)
    text = copy_caption(poster)
    assert text.startswith("Neuer Titel")
    assert text.endswith("\n🎯 bike: neu · „54 cm“\n🎯 rad: ovp")


def test_a_post_whose_match_rule_the_thread_no_longer_passes_keeps_the_line_it_shows(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = cfg_of(watch(match=MatchRule(all=("unbenutzt",), any=("ovp",))))
    site.descriptions["1"] = "<p>unbenutzt ovp</p>"
    post_threads(site, store, poster, cfg, 1)
    n = len(tg.sent)
    site.descriptions["1"] = "<p>unbenutzt</p>"  # `any` fails now; `all` would still be a hit
    site.threads[0]["title"] = "Neuer Titel"
    recheck(site, store, poster, cfg, wall)
    edit = after(tg, n)[0]
    assert caption(edit).startswith("Neuer Titel")
    assert caption(edit).endswith("/deals/deal-1-1\n🎯 Treffer: unbenutzt · ovp")


def test_the_line_of_a_header_with_an_empty_line_before_the_link_is_still_found(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram, wall: Wall
):
    cfg = cfg_of(watch(match=MatchRule(any=("ovp",))))
    site.descriptions["1"] = "<p>ovp</p>"
    post_threads(site, store, poster, cfg, 1, heart=False)
    key = post_key("all", "1")
    first = store.posts.first_message(key)
    assert first is not None
    lines = (first.text or "").split("\n")
    store.posts.update_message(first.chat_id, first.message_id,
                               text="\n".join([*lines[:-2], "", *lines[-2:]]))
    assert store.posts.match_reason(key) == "🎯 Treffer: ovp"


def test_a_term_only_in_the_description_is_not_posted_when_all_is_scoped_to_the_title(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    from watchconfig import MatchIn

    site.descriptions["1"] = "<p>ovp</p>"
    rule = MatchRule(all=("ovp",), all_in=MatchIn.TITLE)
    post_threads(site, store, poster, cfg_of(watch(match=rule)), 1, heart=False)
    assert tg.sent == []
    site.descriptions["1"] = "<p>nichts</p>"
    rule = MatchRule(all=("ovp",), all_in=MatchIn.DESCRIPTION)
    post_threads(site, store, poster, cfg_of(watch(name="other", match=rule)), 1,
                 heart=False, title="Kopfhörer OVP")
    assert tg.sent == []


def test_the_reason_shows_only_what_hit_in_the_scoped_text(
    site: FakeMydealz, store: Store, poster: Poster, tg: FakeTelegram
):
    from watchconfig import MatchIn

    site.descriptions["1"] = "<p>ovp</p>"
    rule = MatchRule(any=("ovp", "kopfhörer"), any_in=MatchIn.TITLE)
    post_threads(site, store, poster, cfg_of(watch(match=rule)), 1, heart=False,
                 title="Kopfhörer")
    assert tg.sent[0].media[0]["caption"].endswith("\n🎯 Treffer: kopfhörer")
