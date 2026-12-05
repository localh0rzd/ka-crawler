# Spec: never miss an update on a Hearted item

Status: ready-for-agent

Design agreed with the user on 2026-12-05. Vocabulary: `packages/tgpost/CONTEXT.md` (**Hearted**, **Hearted chat**, **Hearted copy**, **Change notice**), `CONTEXT-MAP.md` (**Source**, **Watch**, **Known chat**, **Admin chat**). Architecture decision: `docs/adr/0004-hearted-items-are-copied-and-followed-by-item.md`.

## Problem Statement

When I heart a Post, its item is re-checked and the Post is edited when the item changes. Telegram never notifies about an edit, and the Watch chats are busy and muted, so I miss price drops, reservations and items going away. Pausing or removing a Watch also silently stops its Hearted re-checks.

## Solution

Changes that matter send a **Change notice**, a new message. Hearted items are reposted into one **Hearted chat**, which I can keep unmuted. There the **Hearted copy** is kept up to date and the notices reply to it. Following belongs to the item and lasts until I stop it or the item is gone, whatever happens to its Watch.

## Decisions

1. **Change notice.** At most one per re-check of a Hearted item, listing every change that matters: price (either direction, `💶 120 € → 90 €`), reserved / Expired on or off (`⏳ Reserviert`, `✅ wieder verfügbar`), gone (`❌ Nicht mehr verfügbar`). It opens with the item's title so it reads on its own. Each Source decides which of its changes count. mydealz Temperature and any title, description, photo or location change are only edited in, never notified.
2. **Where a notice goes.** It is a reply to the Hearted copy, posted in the Hearted chat itself (in Comments mode, the channel, not the discussion group). Without a Hearted chat it is a reply to the original Post, in the original's chat. If that original was deleted for no longer matching, the item is first posted again in its Watch's chat.
3. **Hearted chat.** One for all Sources, optional, set from the Admin chat like the default chat: chosen among Known chats whose check passed. Its rights check additionally requires delete rights and that ❤ and 💔 are allowed reactions. A chat that turns unusable warns in the Admin chat, like any chat in use.
4. **Hearted copy.** When an item becomes Hearted and a Hearted chat is set, the item is posted there in full (same Post layout, Comments mode supported), naming its Source and every Watch it came from. The copy is now the one edited and replied to. The original is never edited again, except once to add a marker linking to the copy (`❤ → Merkliste`, best effort).
5. **One copy per item per Source.** Hearted state is keyed by (source, item id), not by (source, watch, item id). Hearting a second Post of an already Hearted item only marks that Post with a link to the existing copy, and the copy then names that Watch too. Existing hearts are merged by item when this ships.
6. **Starting and stopping.** A ❤ on any message of a Post starts following. Following stops when the ❤ is removed from the original (while it exists), when a 💔 is put on any message of the copy (channels report counts: a 💔 count above 0 is enough), or when the item is gone. Hearting again after a stop starts afresh with a new copy. A ❤ on an original whose copy was deleted also makes a new copy.
7. **What happens to the copy.** A stop deletes the copy. If it cannot be deleted, it is edited to `✖ Nicht mehr verfolgt` and dropped from the Message map. A gone item's copy stays, marked `❌ Nicht mehr verfügbar`, with a Change notice, and following ends. For mydealz, "gone" is a deleted Thread or one Expired for longer than `expired_watch_days`. Becoming Expired is itself a notice.
8. **Following outlives the Watch.** An item that no longer matches its Watch stays Hearted: its original is deleted as today, but its copy is kept and updated. Pausing a Watch does not pause its Hearted items. Removing a Watch keeps its Hearted items followed, and the removal confirmation says so ("3 Hearted items stay followed"). This supersedes decisions 10 and 11 of `.scratch/admin-chat/spec.md` for Hearted items.
9. **Re-check schedule.** Kleinanzeigen gets a `hearted_interval` Source setting (default: `interval`, shown on the Settings screen and in `/settings`). Hearted listings are re-checked on it independently of their Watch's poll, including listings of paused or removed Watches. They are still not re-fetched twice in one cycle when the results page already brought them. mydealz keeps `recheck_interval`.
10. **Setting, changing, unsetting the Hearted chat.** Setting it copies every currently Hearted item into it, paced like any other send. Changing it does the same for the new chat. Copies in the former chat are no longer edited, deleted or replied to. Unsetting it returns to notices as replies to the originals (decision 2).
11. **Without a Hearted chat** everything works as today, plus Change notices: the original Post is the one edited, and un-hearting it is the only stop.

## Docs to update during implementation

- `DESIGN.md` "Keeping posts up to date": Change notices, the Hearted copy, item-keyed hearts, the 💔 stop, the separate Kleinanzeigen re-check, and no-longer-matching keeping the copy.
- `README.md`: setting up the Hearted chat (rights, allowed reactions ❤ and 💔), muting the Watch chats.

## Out of scope

- Per-user following (each person only notified about their own hearts). Channel reactions are anonymous. One shared Hearted chat it is.
- Notifying about title, description, photo or Temperature changes.
- Configurable notice rules per Watch.
- Moving or cleaning up copies left in a former Hearted chat.
