"""The Post value, its key, and what is remembered of the Telegram messages it became."""

from __future__ import annotations

from dataclasses import dataclass

CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096
ALBUM_LIMIT = 10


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


@dataclass(frozen=True)
class SentMessage:
    """One Telegram message of a Post, as stored in the Message map.

    `role` is "album" (photo slot `pos`), "header" (text header / first text chunk),
    "desc" (body chunk `pos`) or "extra" (extra photo `pos`). `photo_url` is the Post photo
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


def fit_caption(title: str, tail: str, prefix: str = "") -> str:
    """`prefix + title + tail` within the caption limit; the title is trimmed first so the
    tail (details, link) survives."""
    room = CAPTION_LIMIT - len(prefix) - len(tail)
    if len(title) > room:
        title = title[: max(room - 1, 0)] + "…"
    return (prefix + title + tail)[:CAPTION_LIMIT]


def header_text(post: Post) -> str:
    """The text-only header of a Post: marker, caption, then the link."""
    prefix = post.marker + "\n" if post.marker else ""
    return (prefix + post.caption + "\n" + post.link)[:MESSAGE_LIMIT]


def album_caption(post: Post) -> str:
    """The caption of a Post's first photo, within the caption limit."""
    title, newline, details = post.caption.partition("\n")
    prefix = post.marker + "\n" if post.marker else ""
    return fit_caption(title, newline + details + "\n" + post.link, prefix)


def marked_caption(caption: str, marker: str) -> str:
    """A posted caption with `marker` in front of it, within the caption limit."""
    title, newline, details = caption.partition("\n")
    return fit_caption(title, newline + details, marker)
