"""The Match reason: the last line of a Post's caption, what the listing hit in its Watch's
Match rule; kept current on updates, per Watch on the Hearted copy, printed by a dry run."""

from __future__ import annotations

from typing import Any

import pytest

from ka_crawler.cycle import RuntimeState
from ka_crawler.posting import SOURCE, post_key
from ka_crawler.store import Store
from tgpost import CAPTION_LIMIT, copy_key
from tgpost.testing import FakeClock

from .conftest import (
    CHAT, World, item, listing_html, listing_id, make_config, make_search, with_description,
    with_title,
)
from .test_change_notices import notices
from .test_cycle import cycle
from .test_hearted_copy import HEARTED, CopyScene, data, to
from .test_update import Scene

NAME = "private_vb"
AD = listing_id(NAME)
RULE = {"all": ["unbenutzt"], "any": ["OVP", "originalverpackt"], "regex": r"\b(52|54) ?cm\b"}
TEXT = "Unbenutzt, ovp und Originalverpackt, Rahmen 54 cm"
LINE = "🎯 Treffer: unbenutzt · OVP · originalverpackt · „54 cm“"


def caption(scene: Scene) -> str:
    return scene.first().text or ""


def test_a_post_ends_with_the_match_reason_after_the_link(store: Store, clock: FakeClock):
    s = Scene(store, clock, desc=TEXT, match=RULE)
    s.cycle()
    text = caption(s)
    assert text.endswith(f"\n{LINE}")
    assert text.index("https://www.kleinanzeigen.de") < text.index("🎯")
    sent = [r for r in s.w.sent if r.method == "sendMediaGroup"][0]
    assert sent.media[0]["caption"] == text


def test_terms_are_shown_as_configured_and_duplicates_dropped_case_insensitively(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, desc="unbenutzt. OVP, ovp, 54 cm und 54 CM, 52cm",
              match={"all": ["Unbenutzt"], "any": ["ovp", "OVP"], "regex": r"\b(52|54) ?cm\b"})
    s.cycle()
    assert caption(s).endswith("\n🎯 Treffer: Unbenutzt · ovp · „54 cm“ · „52cm“")


@pytest.mark.parametrize("rule", [{}, {"none": ["defekt"]}, {"price": {"max": 500}}])
def test_a_watch_without_all_any_or_regex_posts_no_match_reason(
    store: Store, clock: FakeClock, rule: dict[str, Any]
):
    s = Scene(store, clock, desc=TEXT, match=rule)
    s.cycle()
    assert s.rows() and "🎯" not in caption(s)


def test_a_post_without_photos_has_the_match_reason_at_the_end_of_its_header(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, photos=[], desc=TEXT, match=RULE)
    s.cycle()
    (header,) = s.rows("header")
    assert "https://" in (header.text or "")
    assert (header.text or "").split("\n\n")[0].endswith(LINE)


def test_in_comments_mode_the_match_reason_is_in_the_channel_post(store: Store, clock: FakeClock):
    s = Scene(store, clock, desc=TEXT, match=RULE, comments=True)
    s.cycle()
    assert s.rows("album")[0].chat_id != s.rows("desc")[0].chat_id
    assert (s.rows("album")[0].text or "").endswith(LINE)


def test_a_caption_near_the_limit_keeps_its_base_and_shortens_the_match_reason(
    store: Store, clock: FakeClock
):
    title = "T" * 800
    many = [f"begriff{i:02d}" for i in range(40)]
    s = Scene(store, clock, title=title, desc=" ".join(many), match={"any": many})
    s.cycle()
    text = caption(s)
    assert len(text) <= CAPTION_LIMIT
    base, _, reason = text.partition("\n🎯 ")
    assert base.startswith(title + "\n") and base.splitlines()[-1].startswith("https://")
    assert reason.startswith("Treffer: begriff00 · begriff01") and reason.endswith("…")


def test_a_caption_with_no_room_for_the_match_reason_drops_it(store: Store, clock: FakeClock):
    s = Scene(store, clock, title="T" * 1100, desc="ovp", match={"any": ["ovp"]})
    s.cycle()
    text = caption(s)
    assert len(text) <= CAPTION_LIMIT and "🎯" not in text
    assert text.splitlines()[-1].startswith("https://")  # the link is whole and last


def test_a_hearted_listing_whose_text_hits_other_terms_is_edited_without_a_change_notice(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, desc="ovp", match={"any": ["ovp", "neu"]}, price="120 €")
    s.cycle()
    assert caption(s).endswith("\n🎯 Treffer: ovp")
    s.watch()
    n = len(s.w.sent)
    s.set(desc="ovp und neu")
    s.cycle()
    edits = [data(r) for r in s.since(n) if r.method == "editMessageCaption"]
    assert [e["caption"].rsplit("\n", 1)[1] for e in edits] == ["🎯 Treffer: ovp · neu"]
    assert notices(s, n) == []
    assert caption(s).endswith("\n🎯 Treffer: ovp · neu")


def test_a_post_sent_before_the_match_reason_is_edited_once_on_the_next_recheck(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, desc=TEXT, match=RULE)
    s.cycle()
    s.watch()
    row = s.first()
    store.posts.update_message(row.chat_id, row.message_id, text=(row.text or "").rsplit("\n", 1)[0])
    n = len(s.w.sent)
    s.cycle()
    edits = [data(r) for r in s.since(n) if r.method == "editMessageCaption"]
    assert len(edits) == 1 and edits[0]["caption"].endswith(f"\n{LINE}")
    assert notices(s, n) == []


def test_a_paused_watchs_post_keeps_the_match_reason_it_shows(store: Store, clock: FakeClock):
    s = Scene(store, clock, desc=TEXT, match=RULE, price="120 €")
    s.cycle()
    s.watch()
    s.cfg = make_config()  # the Watch is paused: its rules are unknown
    s.set(title="Neuer Titel")
    s.cycle()
    assert "Neuer Titel" in caption(s) and caption(s).endswith(f"\n{LINE}")


def test_a_dry_run_prints_the_match_reason_with_each_match(clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos", with_description(listing_html("no_photos"), "Unbenutzt und ovp, 54 cm"))
    printed: list[str] = []
    cycle(w, clock, Store(":memory:"), make_config(make_search(match=RULE)),
          dry_run=True, out=printed.append)
    assert "  🎯 Treffer: unbenutzt · OVP · „54 cm“" in printed
    assert w.tg_calls == 0
    quiet: list[str] = []
    cycle(w, clock, Store(":memory:"), make_config(make_search()), dry_run=True, out=quiet.append)
    assert quiet and not any("🎯" in line for line in quiet)


# ---- the Hearted copy ----------------------------------------------------------------------
class Duo:
    """One listing that two Watches, "rad" and "bike", both posted; each has its own Match rule."""

    def __init__(self, store: Store, clock: FakeClock, rad: dict[str, Any], bike: dict[str, Any]):
        self.store, self.clock = store, clock
        self.w = World()
        self.w.set_search(item(NAME))
        self.set("ovp neu 54 cm")
        self.cfg = make_config(make_search(name="rad", chat_id=CHAT, match=rad),
                               make_search(name="bike", chat_id=CHAT + 1, match=bike))
        store.mark_seeded("rad")
        store.mark_seeded("bike")
        self.cycle()

    def set(self, desc: str) -> None:
        self.w.add_listing(NAME, with_description(listing_html(NAME), desc))

    def cycle(self) -> None:
        cycle(self.w, self.clock, self.store, self.cfg, state=RuntimeState(),
              hearted_chat=lambda: HEARTED)

    def heart(self, search: str) -> None:
        row = self.store.posts.messages(post_key(search, AD))[0]
        self.w.heart(row.chat_id, row.message_id)

    def copy_caption(self) -> str:
        return self.store.posts.messages(copy_key(SOURCE, AD, HEARTED))[0].text or ""

    def copy_edits(self, n: int) -> list[dict[str, Any]]:
        return [data(r) for r in self.w.sent[n:] if r.method == "editMessageCaption"
                and to(r, HEARTED)]


def duo(store: Store, clock: FakeClock) -> Duo:
    d = Duo(store, clock, {"any": ["ovp", "x1"]}, {"any": ["neu"], "regex": r"\d+ ?cm"})
    d.heart("rad")
    d.heart("bike")
    d.cycle()
    return d


def test_a_copy_from_two_watches_shows_a_line_per_watch(store: Store, clock: FakeClock):
    d = duo(store, clock)
    text = d.copy_caption()
    assert text.endswith("\n🎯 bike: neu · „54 cm“\n🎯 rad: ovp")
    assert text.index("https://www.kleinanzeigen.de") < text.index("🎯")


def test_a_copy_from_one_watch_shows_the_plain_match_reason_like_the_original(
    store: Store, clock: FakeClock
):
    s = CopyScene(store, clock, desc=TEXT, match=RULE)
    s.cycle()
    s.watch()
    assert (s.copy_rows()[0].text or "").endswith(f"\n{LINE}")
    assert (caption(s)).endswith(f"\n{LINE}")  # the original keeps its own line


def test_a_watch_the_item_no_longer_matches_loses_its_line_and_the_other_keeps_it(
    store: Store, clock: FakeClock
):
    d = duo(store, clock)
    n = len(d.w.sent)
    d.set("nur neu, 54 cm")  # rad (any: ovp, x1) no longer matches
    d.cycle()
    assert d.copy_caption().endswith("\n🎯 bike: neu · „54 cm“")
    assert "🎯 rad" not in d.copy_caption()
    assert [e["caption"] for e in d.copy_edits(n)] == [d.copy_caption()]
    assert notices_of(d, n) == []
    d.set("nichts passendes")
    d.cycle()
    assert "🎯" not in d.copy_caption()


def notices_of(d: Duo, n: int) -> list[Any]:
    return [r for r in d.w.sent[n:] if r.method == "sendMessage" and r.json is not None
            and "reply_parameters" in r.json]


def test_a_watch_with_an_empty_match_rule_contributes_no_line(store: Store, clock: FakeClock):
    d = Duo(store, clock, {"any": ["ovp"]}, {})
    d.heart("rad")
    d.heart("bike")
    d.cycle()
    assert d.copy_caption().endswith("\n🎯 rad: ovp")


def test_many_watches_near_the_limit_shorten_the_match_reason_lines_never_the_base(
    store: Store, clock: FakeClock
):
    w = World()
    w.set_search(item(NAME))
    terms = [f"begriff{i:02d}" for i in range(12)]
    w.add_listing(NAME, with_title(with_description(listing_html(NAME), " ".join(terms)), "T" * 700))
    searches = [make_search(name=f"watch{i}", chat_id=CHAT + i, match={"any": terms})
                for i in range(8)]
    cfg = make_config(*searches)
    for i in range(8):
        store.mark_seeded(f"watch{i}")
    run = lambda: cycle(w, clock, store, cfg, state=RuntimeState(),  # noqa: E731
                        hearted_chat=lambda: HEARTED)
    run()
    row = store.posts.messages(post_key("watch0", AD))[0]
    w.heart(row.chat_id, row.message_id)
    run()
    text = store.posts.messages(copy_key(SOURCE, AD, HEARTED))[0].text or ""
    assert len(text) <= CAPTION_LIMIT and "T" * 700 in text
    base, _, reason = text.partition("\n🎯 ")
    assert base.splitlines()[-1].startswith("https://")
    assert reason.startswith("watch0: begriff00") and reason.endswith("…")


# ---- review fixes: empty location, paused copy lines, partial hits ---------------------------
def test_a_paused_watch_keeps_its_line_on_the_hearted_copy(store: Store, clock: FakeClock):
    d = duo(store, clock)
    assert d.copy_caption().endswith("\n🎯 bike: neu · „54 cm“\n🎯 rad: ovp")
    d.cfg = make_config(make_search(name="bike", chat_id=CHAT + 1, match={"any": ["neu"], "regex": r"\d+ ?cm"}))
    d.w.add_listing(NAME, with_title(with_description(listing_html(NAME), "ovp neu 54 cm"), "Neuer Titel"))
    d.cycle()  # rad is paused: its rules are unknown
    assert "Neuer Titel" in d.copy_caption()
    assert d.copy_caption().endswith("\n🎯 bike: neu · „54 cm“\n🎯 rad: ovp")


def test_a_post_that_no_longer_matches_keeps_the_stored_line_not_partial_hits(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, desc="unbenutzt und ovp", match={"all": ["unbenutzt"], "any": ["ovp"]}, price="120 €")
    s.cycle()
    assert caption(s).endswith("\n🎯 Treffer: unbenutzt · ovp")
    s.watch()
    n = len(s.w.sent)
    s.set(desc="nur unbenutzt", price="90 €")  # the Post is deleted, posted again for its notice
    s.cycle()
    assert len(notices(s, n)) == 1
    assert "🎯" not in caption(s)  # it matches no more: no partial hits on the reposted Post
    s.set(desc="nur unbenutzt", price="80 €")  # kept though it does not match: edited, no partial hits
    s.cycle()
    assert "🎯" not in caption(s)


def test_the_match_reason_of_a_caption_with_an_empty_location_survives_a_paused_watch(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, desc=TEXT, match=RULE, price="120 €")
    s.cycle()
    s.watch()
    row = s.first()
    text = row.text or ""
    assert store.posts.match_reason(post_key("rad", s.ad)) == LINE
    lines = text.split("\n")
    emptied = "\n".join(lines[:2] + [""] + lines[3:])  # an empty location line inside the caption
    store.posts.update_message(row.chat_id, row.message_id, text=emptied)
    assert store.posts.match_reason(post_key("rad", s.ad)) == LINE
    s.cfg = make_config()
    s.set(title="Neuer Titel")
    s.cycle()
    assert caption(s).endswith(f"\n{LINE}")


def test_a_term_found_inside_a_word_shows_the_word_with_the_hit_part_bold(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, desc="Originalverpackt, Rahmenhöhe 54 cm", match={"any": ["verpackt"]})
    s.cycle()
    sent = [r for r in s.w.sent if r.method == "sendMediaGroup"][0]
    shown = sent.media[0]["caption"]
    assert shown.endswith("\n🎯 Treffer: Originalverpackt")
    start = len(shown.encode("utf-16-le")) // 2 - len("verpackt")
    assert sent.media[0]["caption_entities"] == [
        {"type": "bold", "offset": start, "length": len("verpackt")}]


# ---- where each matcher looks (`match.in`) ------------------------------------------------------
def test_a_term_only_in_the_description_does_not_post_when_all_is_scoped_to_the_title(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, title="Rennrad", desc="Unbenutzt",
              match={"all": ["unbenutzt"], "all_in": "title"})
    s.cycle()
    assert s.w.sent == []


def test_an_any_term_scoped_to_the_title_is_not_found_in_the_description(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, title="Rennrad unbenutzt", desc="ovp",
              match={"all": ["unbenutzt"], "any": ["ovp"], "all_in": "title", "any_in": "title"})
    s.cycle()
    assert s.w.sent == []


def test_a_scoped_term_posts_when_found_there_and_the_reason_lists_the_hits(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, title="Rennrad unbenutzt", desc="ovp",
              match={"all": ["unbenutzt"], "any": ["ovp"], "all_in": "title"})
    s.cycle()
    assert caption(s).endswith("\n🎯 Treffer: unbenutzt · ovp")


def test_a_none_term_scoped_to_the_title_does_not_reject_a_description_mention(
    store: Store, clock: FakeClock
):
    s = Scene(store, clock, title="Rennrad", desc="nicht defekt",
              match={"none": ["defekt"], "none_in": "title"})
    s.cycle()
    assert s.w.sent != []
