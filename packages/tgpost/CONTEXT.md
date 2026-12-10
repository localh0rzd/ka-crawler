# Telegram posting

Shared by both watchers: everything about Telegram, nothing about where the items come from.

## Language

**Post**:
What a watcher wants shown in a chat for one item: photos, caption, body text and link, and the Match reason line after the link. One Post exists per (source, watch name, item id), but an item is shown once per chat: when another Watch's Post already shows it in the same chat, `send_post` sends nothing (the Source still counts it as notified). Different chats each get it.
_Avoid_: notification, message (a Post is usually several Telegram messages)

**Message map**:
The record of which Telegram messages make up a Post (photos, header, body chunks, extra photos, the Button message), so the Post can be edited or deleted later.

**Button message**:
The small message right before a Post that shows the Post's title and is the one message of the Post that notifies (the Post follows silently), with the inline buttons 🗑 Löschen and ❤ Merken / ❤ Gemerkt; a role of the Message map (`buttons`) of its own, so it goes with the Post when the Post is deleted and is never edited with it. Not sent for Hearted copies or old Posts. Only members of the Admin chat may press the buttons; 🗑 dismisses the Post, ❤ hearts it or, when the item is Hearted, takes its hearts off. In Comments mode its automatic forward in the discussion group is deleted.
_Avoid_: keyboard message

**Hearted**:
A Post's item is hearted (followed) from the moment one of the Post's messages gets a ❤ reaction until it is stopped: the ❤ is removed from the original, a 💩 is put on its Hearted copy, or the item is gone. Its item is re-checked, its Post (or Hearted copy) kept up to date, and changes that matter get a Change notice. Hearting again after a stop starts afresh. Hearted belongs to the item within its Source, not to one Post: hearting a second Post of the same item (from another Watch) changes nothing but a marker. An item stays hearted when it no longer matches, and when its Watch is paused or removed.
_Avoid_: favourite, starred

**Dismissed**:
An item a 💩 on one of a Watch's own Posts (not a Hearted copy) removed for that Watch: the Post is deleted, its hearts are cleared (the item's Hearted copy stops if no Post of it stays hearted), and the Watch never posts, rechecks or edits it again. Belongs to the (source, watch, item), so another Watch's Post of the item stays. A 💩 on a Hearted copy only stops following.
_Avoid_: hidden, blocked

**Hearted chat**:
The one chat (a Known chat, Comments mode allowed) that Hearted Posts are copied to, so it can stay unmuted while the Watches' chats are muted. Optional: without it, Change notices are sent as replies to the original Post.
_Avoid_: watchlist, Merkliste (as a term; fine as display text)

**Hearted copy**:
The full repost of a Hearted item in the Hearted chat, one per item per Source, naming every Watch it came from, with one `🎯 <Watch>: …` Match reason line per Watch it still matches (plain `🎯 Treffer: …` for one line and one Watch). Once it exists it is the one kept up to date and the one Change notices reply to (as channel messages, not in the comments); the original is no longer edited and gets a marker linking to the copy. Stopping deletes the copy (or marks it, if it cannot be deleted); a gone item's copy stays, marked. Copies left in a former Hearted chat are no longer touched.
_Avoid_: mirror, clone

**Change notice**:
A short new message about a Hearted item, at most one per re-check, listing every change that matters: price (either way), reserved/expired on or off, gone. It exists because edits to a Post never notify anyone. Which changes count is the Source's call; other changes are only edited into the Post.
_Avoid_: update (too vague: every edit is an update), alert

**Comments mode**:
Posting to a channel with a linked discussion group: the caption goes into the channel post, the body into its comment thread.

**Formatting markers**:
Bold and strikethrough in a Post's caption or text are kept as control characters (`bold()`, `strike()`; `BOLD_START/END`, `STRIKE_START/END`) in the text and the Message map, and turned into Telegram entities (UTF-16 offsets, `entities()`) only when the Poster sends or edits. `plain()` strips them for display elsewhere. No `parse_mode` is used.
