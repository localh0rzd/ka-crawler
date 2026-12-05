"""The Hearted copy: a Hearted item reposted in full in the Hearted chat.

The copy is a Post of its own in the Message map (key `copy_key`), one per (Source, item,
Hearted chat). Once it exists it is the only Post of the item that is edited and the one Change
notices reply to; the original gets one `❤ → Merkliste` marker with a link to the copy and is
never edited again.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import replace

from .poster import PostSender, is_missing_message
from .post import MATCH_REASON_PREFIX, Post, PostKey, match_reason_line, shown_match_reason
from .store import PostStore, copy_key, display_watch
from .telegram import TelegramError

log = logging.getLogger(__name__)

MARKER = "❤ → Merkliste"
STOPPED_TEXT = "✖ Nicht mehr verfolgt"  # what a copy that cannot be deleted shows after a stop


def copy_match_reason(
    reasons: Mapping[str, Sequence[str]], watches: tuple[str, ...],
    kept: Mapping[str, str] | None = None,
) -> str:
    """The Match reason of a copy: one `🎯 <Watch>: …` line per Watch (in the order of
    `watches`, then any other in `reasons` or `kept`) that has hits. `reasons` maps a Watch to
    the hits of its Match rule; `kept` maps a Watch whose rule cannot be read any more to the
    hits its line showed before. Plain `🎯 Treffer: …` only when there is exactly one line and
    the copy names exactly one Watch."""
    kept = kept or {}
    shown = {w: " · ".join(reasons[w]) if reasons.get(w) else kept.get(w, "")
             for w in dict.fromkeys([*watches, *reasons, *kept])}
    lines = {w: hits for w, hits in shown.items() if hits}
    if len(lines) == 1 and len({display_watch(w) for w in watches} | {display_watch(w) for w in lines}) == 1:
        return match_reason_line([next(iter(lines.values()))])
    return "\n".join(match_reason_line([hits], display_watch(w)) for w, hits in lines.items())


def shown_copy_lines(text: str, watches: tuple[str, ...]) -> dict[str, str]:
    """Watch -> the hits its line shows in a posted copy (`text` is the copy's first
    message). A plain `🎯 Treffer: …` belongs to the one Watch the copy names."""
    lines: dict[str, str] = {}
    names = {display_watch(w): w for w in watches}
    for line in shown_match_reason(text).split("\n"):
        name, _, hits = line[len(MATCH_REASON_PREFIX):].partition(": ")
        if name == "Treffer" and len(names) == 1:
            lines[next(iter(names.values()))] = hits
        elif name in names:
            lines[names[name]] = hits
    return lines


def copy_post(
    post: Post, source: str, watches: tuple[str, ...],
    reasons: Mapping[str, Sequence[str]] | None = None,
    kept: Mapping[str, str] | None = None,
) -> Post:
    """The Post as the copy shows it: the original's layout plus a line naming the Source and
    every Watch the item came from. With `reasons` (Watch -> hits of its Match rule, for the
    Watches the item still matches) the copy's Match reason is built from them
    (`copy_match_reason`); without, the Post's own is kept."""
    names = list(dict.fromkeys(display_watch(w) for w in watches))
    line = f"🔎 {source}: {', '.join(names)}" if names else f"🔎 {source}"
    shown = post if reasons is None else replace(
        post, match_reason=copy_match_reason(reasons, watches, kept))
    return replace(shown, caption=post.caption + "\n" + line)


def message_link(chat_id: int, message_id: int) -> str | None:
    """A t.me link to a message of a channel or supergroup (`-100…` ids); None for a chat
    that has no such link."""
    text = str(chat_id)
    if not text.startswith("-100") or len(text) <= 4:
        return None
    return f"https://t.me/c/{text[4:]}/{message_id}"


class HeartedCopies:
    """Keeps the Hearted copies of one Source: creates them (crash-safe), keeps them up to
    date and marks the originals."""

    def __init__(self, store: PostStore, poster: PostSender, source: str) -> None:
        self._store, self._poster, self._source = store, poster, source

    def _hearted_originals(self, item_id: str) -> list[PostKey]:
        return [k for k in self._store.posts_of_item(self._source, item_id)
                if self._store.is_hearted(k)]

    def _vanished(self, item_id: str, chat_id: int) -> bool:
        """The copy was sent in full but none of its messages is in the Message map any more:
        it was deleted by hand (an edit found it gone), or it is a gone item's copy."""
        rec = self._store.copy(self._source, item_id, chat_id)
        return (rec is not None and rec.done
                and self._store.first_message(copy_key(self._source, item_id, chat_id)) is None)

    def exists(self, item_id: str, chat_id: int) -> bool:
        """The item has a copy in the Hearted chat (it may still be being sent). A stopped copy
        or one deleted by hand does not count: a heart makes a new one."""
        rec = self._store.copy(self._source, item_id, chat_id)
        return rec is not None and not rec.stopped and not self._vanished(item_id, chat_id)

    def target(self, item_id: str, chat_id: int) -> PostKey | None:
        """The copy a Change notice replies to: sent in full, still tracked and not stopped."""
        rec = self._store.copy(self._source, item_id, chat_id)
        key = copy_key(self._source, item_id, chat_id)
        if rec is None or rec.stopped or not rec.done or self._store.first_message(key) is None:
            return None
        return key

    def has_stopped(self, chat_id: int) -> bool:
        """Some copy in the Hearted chat was stopped and still has to be ended."""
        return bool(self._store.stopped_copies(self._source, chat_id))

    def end_stopped(self, chat_id: int) -> list[str]:
        """End every stopped copy in the Hearted chat (`end`); the ids of the items whose copy
        could not be ended (Telegram failed; the next call tries again) stay in the list
        returned. Raises nothing."""
        failed: list[str] = []
        for item_id in self._store.stopped_copies(self._source, chat_id):
            try:
                self.end(item_id, chat_id)
            except TelegramError as exc:
                log.warning("deleting the Hearted copy of %s failed: %s", item_id, exc)
                failed.append(item_id)
        return failed

    def end(self, item_id: str, chat_id: int) -> None:
        """Delete the copy and forget it (following stopped). A message Telegram refuses to
        delete is edited to `STOPPED_TEXT` and dropped from the Message map, like one that is
        already gone; when even that fails for good (Telegram refuses, 400 / 403), the copy
        is dropped from the map as it stands. A failure that may pass (network, 5xx, rate
        limit) raises TelegramError and leaves the copy stopped for the next try. The record
        never resumes: a later heart makes a new copy."""
        key = copy_key(self._source, item_id, chat_id)
        try:
            self._poster.delete_post(key, STOPPED_TEXT)
        except TelegramError as exc:
            if exc.status_code not in (400, 403):
                raise
            log.warning("could not delete the Hearted copy of %s (%s); marking it", item_id, exc)
            try:
                self._poster.mark_gone(key, STOPPED_TEXT + "\n")
            except TelegramError as again:
                log.warning("could not mark the Hearted copy of %s either: %s", item_id, again)
        self._store.drop_copy(self._source, item_id, chat_id)

    def finish(self, item_id: str, chat_id: int) -> None:
        """The item is gone and its copy was marked (it stays in the Hearted chat, out of the
        Message map): forget the record, so a later heart makes a new copy."""
        self._store.drop_copy(self._source, item_id, chat_id)

    def lost(self, item_id: str, chat_id: int, exc: TelegramError) -> bool:
        """`exc` came from an edit or reply on the copy. If it says the message is gone (the
        copy was deleted by hand), forget the copy so the next heart makes a new one; True then."""
        if not is_missing_message(exc):
            return False
        log.warning("the Hearted copy of %s was deleted by hand; forgotten", item_id)
        self._store.drop_copy(self._source, item_id, chat_id)
        return True

    def pending(
        self, item_id: str, chat_id: int, followed_by: Sequence[str] = ()
    ) -> bool:
        """The copy of a Hearted item still has to be sent, or to learn of a Watch or mark an
        original (state only, no Telegram call). `followed_by`: the Watches the Source follows
        the item for, which count even when their original is no longer in the Message map
        (deleted for no longer matching): the item still gets its copy."""
        originals = self._hearted_originals(item_id)
        rec = self._store.copy(self._source, item_id, chat_id)
        if rec is None or self._vanished(item_id, chat_id):
            return bool(originals or followed_by)
        names = [k.watch for k in originals] + list(followed_by)
        return (rec.stopped or not rec.done or any(w not in rec.watches for w in names)
                or any(k.watch not in rec.marked for k in originals))

    def sync(
        self, item_id: str, chat_id: int, post: Post, surplus_text: str,
        followed_by: Sequence[str] = (), reasons: Mapping[str, Sequence[str]] | None = None,
        keep: Sequence[str] = (),
    ) -> PostKey | None:
        """Bring the copy of the item in line with `post` (what the item shows now): send it
        if it does not exist, else edit it, add the Watches of the Posts hearted since, and mark
        the originals that have no marker yet. `followed_by`: the Watches the Source follows the
        item for; they are named on the copy and make the item worth a copy even when none of
        its originals is in the Message map any more. `reasons`: the Match rule hits of each
        Watch the item still matches (None: keep `post`'s own Match reason); the copy shows a
        line per Watch, and a Watch that is not in it has no line, except those in `keep` (the
        Watches whose rules the Source cannot read any more: paused or removed), which keep
        the line the copy shows. Returns the copy's key; None when there
        is nothing to copy (no Post of the item is hearted, it is followed by no Watch and no
        copy exists). Raises
        TelegramError; what was confirmed stays and the next call goes on from there.

        Crash safety: the intent is stored before anything is sent, and `send_post` stores the
        progress and the messages after each request. A call after a crash finds the intent,
        goes on with the same key from the stored progress and sends neither a second copy nor
        stops short.

        A copy that was stopped is ended first (never resumed), and one that was deleted by hand
        is forgotten: either way a Hearted item gets a new copy."""
        source, store = self._source, self._store
        originals = self._hearted_originals(item_id)
        rec = store.copy(source, item_id, chat_id)
        if rec is not None and rec.stopped:
            self.end(item_id, chat_id)
            rec = None
        elif rec is not None and self._vanished(item_id, chat_id):
            store.drop_copy(source, item_id, chat_id)
            rec = None
        if rec is None:
            if not originals and not followed_by:
                return None
            names = tuple(dict.fromkeys([*(k.watch for k in originals), *followed_by]))
            store.begin_copy(source, item_id, chat_id, names)
            rec = store.copy(source, item_id, chat_id)
            assert rec is not None
        watches = rec.watches + tuple(dict.fromkeys(
            w for w in [*(k.watch for k in originals), *followed_by] if w not in rec.watches))
        key = copy_key(source, item_id, chat_id)
        kept: dict[str, str] = {}
        if reasons is not None and keep and rec.done:
            head = store.first_message(key)
            before = shown_copy_lines(head.text or "", watches) if head is not None else {}
            kept = {w: before[w] for w in keep if w in before and w not in reasons}
        shown = copy_post(post, source, watches, reasons, kept)
        if not rec.done:
            if watches != rec.watches:
                store.update_copy(source, item_id, chat_id, watches=watches)
            self._poster.send_post(chat_id, key, shown)
            store.update_copy(source, item_id, chat_id, done=True)
        else:
            head = store.first_message(key)
            self._poster.update_post(key, chat_id, shown, surplus_text)
            after = store.first_message(key)
            if head is not None and (after is None or after.message_id != head.message_id):
                # the edit found the head of the copy gone: it was deleted by hand. Take away
                # what is left of it (best effort) and forget it; the item gets a new copy.
                log.warning("the Hearted copy of %s was deleted by hand; forgotten", item_id)
                try:
                    self._poster.delete_post(key, STOPPED_TEXT)
                except TelegramError as exc:
                    log.warning("could not remove what is left of it: %s", exc)
                store.drop_copy(source, item_id, chat_id)
                return None
            if watches != rec.watches:
                store.update_copy(source, item_id, chat_id, watches=watches)
        self._mark_originals(item_id, chat_id, key, originals, rec.marked)
        return key

    def _mark_originals(
        self, item_id: str, chat_id: int, key: PostKey, originals: list[PostKey],
        marked: tuple[str, ...],
    ) -> None:
        """Best effort, once per original Post: the `❤ → Merkliste` marker with a link to the
        copy. A failure is logged and not retried."""
        todo = [k for k in originals if k.watch not in marked]
        if not todo:
            return
        first = self._store.first_message(key)
        link = message_link(first.chat_id, first.message_id) if first is not None else None
        marker = f"{MARKER} {link}" if link else MARKER
        done = list(marked)
        for original in todo:
            try:
                self._poster.mark_post(original, marker)
            except TelegramError as exc:
                log.warning("marking %s/%s with the Hearted copy failed: %s",
                            original.watch, item_id, exc)
            done.append(original.watch)
        self._store.update_copy(self._source, item_id, chat_id, marked=done)
