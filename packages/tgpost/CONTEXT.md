# Telegram posting

Shared by both watchers: everything about Telegram, nothing about where the items come from.

## Language

**Post**:
What a watcher wants shown in a chat for one item: photos, caption, body text and link, and the Match reason line after the link. One Post exists per (source, watch name, item id).
_Avoid_: notification, message (a Post is usually several Telegram messages)

**Message map**:
The record of which Telegram messages make up a Post, so the Post can be edited or deleted later.

**Hearted**:
A Post's item is hearted (followed) from the moment one of the Post's messages gets a ❤ reaction until it is stopped: the ❤ is removed from the original, a 💩 is put on its Hearted copy, or the item is gone. Its item is re-checked, its Post (or Hearted copy) kept up to date, and changes that matter get a Change notice. Hearting again after a stop starts afresh. Hearted belongs to the item within its Source, not to one Post: hearting a second Post of the same item (from another Watch) changes nothing but a marker. An item stays hearted when it no longer matches, and when its Watch is paused or removed.
_Avoid_: favourite, starred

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
