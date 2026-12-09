"""Bold and strikethrough markers become Telegram entities (UTF-16 offsets)."""

from __future__ import annotations

from tgpost import Post, PostKey, Poster, bold, plain, strike
from tgpost.post import entities
from tgpost.testing import FakeTelegram

from .conftest import SOURCE

CHAT = 111
KEY = PostKey(SOURCE, "w", "1")


def test_a_struck_through_part_is_a_strikethrough_entity():
    text, found = entities(f"19,99 € {strike('29,99 €')} -33 %")
    assert text == "19,99 € 29,99 € -33 %"
    assert found == [{"type": "strikethrough", "offset": 8, "length": 7}]


def test_bold_and_strikethrough_can_nest_and_touch():
    text, found = entities(f"a{bold('b' + strike('cd'))}{strike('e')}")
    assert text == "abcde"
    assert found == [
        {"type": "bold", "offset": 1, "length": 3},
        {"type": "strikethrough", "offset": 2, "length": 2},
        {"type": "strikethrough", "offset": 4, "length": 1},
    ]


def test_offsets_count_utf16_units_and_empty_or_unclosed_parts_give_nothing():
    text, found = entities(f"🎯 {strike('x')} {bold('')}{bold('y')} \x10z")
    assert text == "🎯 x y z"
    assert found == [
        {"type": "strikethrough", "offset": 3, "length": 1},
        {"type": "bold", "offset": 5, "length": 1},
    ]


def test_plain_drops_every_marker():
    assert plain(f"{bold('a')}{strike('b')}") == "ab"
    assert plain(strike(f"x{bold('y')}")) == "xy"


def test_a_poster_sends_strikethrough_as_caption_entities_and_edits_them(
    poster: Poster, tg: FakeTelegram
):
    first = Post(("https://img.example/p0",), f"Title\n1 € {strike('2 €')}", "", "https://x/1")
    poster.send_post(CHAT, KEY, first)
    media = tg.sent[0].media[0]
    assert media["caption"].startswith("Title\n1 € 2 €\n")
    assert media["caption_entities"] == [{"type": "strikethrough", "offset": 10, "length": 3}]

    n = len(tg.sent)
    poster.update_post(KEY, CHAT, Post(("https://img.example/p0",),
                                       f"Title\n1 € {strike('3 €')}", "", "https://x/1"), "-")
    [edit] = [r for r in tg.sent[n:] if r.method == "editMessageCaption"]
    assert edit.json is not None
    assert edit.json["caption_entities"] == [{"type": "strikethrough", "offset": 10, "length": 3}]
    assert edit.json["caption"].startswith("Title\n1 € 3 €")
