"""The Post value, its key, and what is remembered of the Telegram messages it became."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096
ALBUM_LIMIT = 10
MATCH_REASON_PREFIX = "🎯 "  # starts every line of a Post's Match reason
# Formatting in a Post's text: kept in the text (and the Message map) between these control
# characters; the Poster sends the text without them and with entities instead.
BOLD_START = "\x0e"
BOLD_END = "\x0f"
STRIKE_START = "\x10"
STRIKE_END = "\x11"
MARKERS = (BOLD_START, BOLD_END, STRIKE_START, STRIKE_END)
_SPANS = {BOLD_START: ("bold", BOLD_END), STRIKE_START: ("strikethrough", STRIKE_END)}


@dataclass(frozen=True)
class PostKey:
    """Identifies one Post: the Source it comes from, the watch (search) it matched, the item."""

    source: str
    watch: str
    item_id: str


@dataclass(frozen=True)
class Post:
    """What a watcher wants shown in a chat for one item.

    `photos` are image URLs (the first one carries the caption). `caption` is the text of the
    caption / header: its first line is the title, the lines after it are details; the `link`
    is appended on a line of its own. A caption that is too long for Telegram loses the end of
    its title, never the details or the link. `text` is the body, sent as follow-up messages
    (or comments); it may be empty. `marker` (e.g. "❌ Abgelaufen") is shown on a line of its
    own in front of the caption; dropping it from a later version of the Post removes it.
    """

    photos: tuple[str, ...]
    caption: str
    text: str
    link: str
    marker: str = ""
    match_reason: str = ""


@dataclass(frozen=True)
class SentMessage:
    """One Telegram message of a Post, as stored in the Message map.

    `role` is "album" (photo slot `pos`), "header" (text header / first text chunk),
    "desc" (body chunk `pos`), "extra" (extra photo `pos`) or "buttons" (the small message before
    the Post that carries the 🗑 / ❤ buttons: never edited with the Post, deleted with it).
    `photo_url` is the Post photo
    the message shows (album / extra), `text` the caption or text sent.
    """

    chat_id: int
    message_id: int
    role: str
    pos: int
    photo_url: str | None = None
    text: str | None = None


@dataclass(frozen=True)
class SendProgress:
    """What of one Post Telegram has already confirmed."""

    album_sent: bool = False
    chunks_sent: int = 0
    post_ids: tuple[int, ...] = ()  # channel message ids of the album / header post (comments mode)
    sent: tuple[SentMessage, ...] = ()  # the messages the last confirmed request added


def split_text(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """Split text into chunks of at most `limit` chars; joining them gives the text back."""
    chunks: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = max(rest.rfind("\n", 0, limit), rest.rfind(" ", 0, limit))
        cut = cut + 1 if cut > limit // 2 else limit
        chunks.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        chunks.append(rest)
    return chunks


def match_reason_line(hits: Sequence[str], watch: str | None = None) -> str:
    """One line of a Match reason: `🎯 Treffer: a · b`, or `🎯 <watch>: a · b` for a Hearted
    copy that names the Watch. Empty without hits."""
    if not hits:
        return ""
    return f"{MATCH_REASON_PREFIX}{'Treffer' if watch is None else watch}: {' · '.join(hits)}"


def bold(text: str) -> str:
    """`text` marked bold (see `BOLD_START`); a bold marker inside it is dropped, a
    strikethrough one stays (the two nest)."""
    return BOLD_START + text.replace(BOLD_START, "").replace(BOLD_END, "") + BOLD_END


def strike(text: str) -> str:
    """`text` marked struck through (see `STRIKE_START`); a strikethrough marker inside it is
    dropped, a bold one stays (the two nest)."""
    return STRIKE_START + text.replace(STRIKE_START, "").replace(STRIKE_END, "") + STRIKE_END


def plain(text: str) -> str:
    """`text` without formatting markers."""
    return text.translate(_NO_MARKERS)


_NO_MARKERS = {ord(m): None for m in MARKERS}


def has_markers(text: str) -> bool:
    return any(m in text for m in MARKERS)


def entities(text: str) -> tuple[str, list[dict[str, object]]]:
    """`text` without formatting markers, and its bold and struck-through parts as Telegram
    entities (UTF-16 offsets), ordered by offset. The two kinds may nest or touch; empty and
    unclosed parts give no entity."""
    out: list[str] = []
    found: list[dict[str, object]] = []
    offset = 0
    open_at: dict[str, int] = {}  # the entity type -> where its open part starts
    ends = {end: kind for kind, end in _SPANS.values()}
    for char in text:
        if char in _SPANS:
            open_at[_SPANS[char][0]] = offset
        elif char in ends:
            kind = ends[char]
            start = open_at.pop(kind, None)
            if start is not None and offset > start:
                found.append({"type": kind, "offset": start, "length": offset - start})
        else:
            out.append(char)
            offset += utf16_len(char)
    found.sort(key=lambda e: (int(str(e["offset"])), -int(str(e["length"]))))
    return "".join(out), found


def utf16_len(text: str) -> int:
    """The length Telegram measures limits in: UTF-16 code units (an emoji is 2)."""
    return len(text.encode("utf-16-le")) // 2


def cut_utf16(text: str, units: int) -> str:
    """The longest start of `text` that is at most `units` UTF-16 code units."""
    if utf16_len(text) <= units:
        return text
    return text.encode("utf-16-le")[: max(units, 0) * 2].decode("utf-16-le", errors="ignore")


def fit_caption(title: str, tail: str, prefix: str = "") -> str:
    """`prefix + title + tail` within the caption limit; the title is trimmed first so the
    tail (details, link) survives."""
    room = CAPTION_LIMIT - utf16_len(prefix) - utf16_len(tail)
    if utf16_len(title) > room:
        title = cut_utf16(title, max(room - 1, 0)) + "…"
    return cut_utf16(prefix + title + tail, CAPTION_LIMIT)


def shorten_match_reason(match_reason: str, room: int) -> str:
    """The Match reason within `room` UTF-16 units, cut only at whole hits and whole lines. A
    line is kept only with its `🎯 <name>: ` and at least one whole hit; the cut is marked by
    `…` at the end of the last kept line. "" when not even one hit fits."""
    if utf16_len(match_reason) <= room:
        return match_reason
    lines = match_reason.split("\n")
    kept: list[str] = []
    used = 0
    for i, line in enumerate(lines):
        sep = 1 if kept else 0
        last = i == len(lines) - 1
        if used + sep + utf16_len(line) <= room - (0 if last else 1):
            kept.append(line)
            used += sep + utf16_len(line)
            continue
        head, colon, hits = line.partition(": ")
        parts = hits.split(" · ")
        budget = room - used - sep - 1  # the `…`
        fit = 0
        while fit < len(parts) and utf16_len(head + colon + " · ".join(parts[: fit + 1])) <= budget:
            fit += 1
        if fit:
            kept.append(head + colon + " · ".join(parts[:fit]) + "…")
        elif kept:
            kept[-1] += "…"
        break
    return "\n".join(kept)


def with_match_reason(base: str, match_reason: str, limit: int) -> str:
    """`base` followed by the Match reason on a line of its own, within `limit`. Never cuts
    `base`: a Match reason that does not fit is shortened at whole hits (`shorten_match_reason`)
    or dropped when not even one hit fits."""
    if not match_reason:
        return base
    shown = shorten_match_reason(match_reason, limit - utf16_len(base) - 1)
    return base + "\n" + shown if shown else base


_REASON_LINE = re.compile(r"🎯 .+?: ")


def is_match_reason_line(line: str) -> bool:
    """`🎯 Treffer: …` or `🎯 <name>: …`."""
    return _REASON_LINE.match(line) is not None


def split_match_reason(caption: str) -> tuple[str, str]:
    """A posted caption as (the caption without its Match reason, the Match reason): the
    trailing lines of the form `🎯 <Treffer or a Watch name>: …`. The first line is never one."""
    lines = caption.split("\n")
    cut = len(lines)
    while cut > 1 and is_match_reason_line(lines[cut - 1]):
        cut -= 1
    return "\n".join(lines[:cut]), "\n".join(lines[cut:])


def shown_match_reason(text: str) -> str:
    """The Match reason inside a posted first message: the block of reason lines right after
    the link line (a text-only header may go on with the description after it)."""
    lines = text.split("\n")
    for i in range(1, len(lines)):
        if is_match_reason_line(lines[i]) and lines[i - 1].startswith("http"):
            end = i
            while end < len(lines) and is_match_reason_line(lines[end]):
                end += 1
            return "\n".join(lines[i:end])
    return ""


def header_text(post: Post) -> str:
    """The text-only header of a Post: marker, caption, then the link, then the Match reason."""
    prefix = post.marker + "\n" if post.marker else ""
    base = cut_utf16(prefix + post.caption + "\n" + post.link, MESSAGE_LIMIT)
    return with_match_reason(base, post.match_reason, MESSAGE_LIMIT)


def album_caption(post: Post) -> str:
    """The caption of a Post's first photo, within the caption limit."""
    title, newline, details = post.caption.partition("\n")
    prefix = post.marker + "\n" if post.marker else ""
    base = fit_caption(title, newline + details + "\n" + post.link, prefix)
    return with_match_reason(base, post.match_reason, CAPTION_LIMIT)


def marked_caption(caption: str, marker: str) -> str:
    """A posted caption with `marker` in front of it, within the caption limit. The Match
    reason at its end gives way before the caption does."""
    base, match_reason = split_match_reason(caption)
    title, newline, details = base.partition("\n")
    return with_match_reason(fit_caption(title, newline + details, marker), match_reason,
                             CAPTION_LIMIT)
