# 09: Keep posted listings up to date in Telegram

**What to build:** Every Telegram message the crawler sends for a listing is mapped to that listing. When I react with a heart to a listing's post, the crawler re-fetches that listing on every check run. If its title, price, description or photos change, it edits the existing Telegram messages to match. If the listing disappears from Kleinanzeigen, the post is marked as gone. If the listing stops matching the search filter, the post is deleted, and it is posted again if it later matches again.

**Blocked by:** 01–08

**Status:** done

## Decisions (agreed with the user 2026-12-02)

### Message ↔ listing map
- Every message sent for a listing is stored with `(chat_id, message_id)` → `(search_name, ad_id)`, plus a role and position: album photo slot `i`, text header (no-photo post), description chunk `i`, extra photo `i` (see Photos). This covers all three delivery modes: plain chat, a channel without a discussion group, and a channel with comments (description chunks live in the discussion group, so they are stored under the discussion group's chat_id).
- The map is written while the listing is sent, as each request is confirmed, using the existing `SendProgress` / `on_progress` resume mechanism. A crash mid-send must not lose ids of messages that were already sent.
- The listing URL and the posted state (photo URLs, caption/header text hash, description hash) are stored so an update can be computed without the search results page.
- Listings posted before this feature have no full map. They are not tracked, and reactions on them are ignored. No backfill.

### Which listings are rechecked: heart reactions
- A listing is **watched** while at least one of its mapped messages has a heart reaction. Accept "❤" and "❤️".
- Reactions arrive via `getUpdates`:
  - channels (anonymous reactions): `message_reaction_count`; a heart count > 0 means hearted.
  - groups / private chats: `message_reaction`; a heart in `new_reaction` means hearted, a heart only in `old_reaction` means un-hearted.
  - The bot must be an admin, and `allowed_updates` must include `message_reaction` and `message_reaction_count`. Every `getUpdates` call must send the same full list (`message`, `message_reaction`, `message_reaction_count`), because Telegram remembers the last list sent and the comment-forward waiting already polls with `["message"]`.
- At the start of each cycle (not in `--once` dry run), drain `getUpdates` (timeout 0) and update hearted flags per message. The forward-wait polling must also record reactions it sees, and the cycle must record forwards it sees, because both read the same update stream.
- Un-hearting every message of a listing stops watching it.
- The watched flag belongs to the listing, not to the message. It survives the post being deleted for no longer matching (see below), so the listing is still rechecked and reposted when it matches again. After a repost, the listing stays watched until a heart is removed from one of its new messages and none of its messages is hearted.

### Recheck
- Every check run, for each search: after processing the results page, re-fetch every watched listing of that search that was not already fetched this cycle. Use the stored URL, the normal KaClient politeness delays and `should_stop` checks. Blocked / FetchError handling stays as today.
- Watched listings that appear on the results page are re-fetched even though they are `notified`, and go through the same update path (don't fetch twice).
- Non-watched posted listings behave as today: never re-fetched.

### What changed → what is edited
Compare the fresh listing against the stored posted state:
- **Caption / header** (title, price, location, link): `editMessageCaption` on album slot 0, or `editMessageText` on the text header.
- **Description**: re-split with `split_text`. Edit chunks whose text changed (`editMessageText`). Send extra chunks as new messages in the same place (comment thread / chat / after the header) when the description grows. Delete surplus chunk messages when it shrinks.
- **Photos** (compare photo URL lists, first `ALBUM_LIMIT` handled as the album):
  - Edit in place: for each existing album slot whose photo URL changed, download the photo and `editMessageMedia` (multipart upload `attach://`). Slot 0 keeps the caption.
  - More photos than album slots: the photos that don't fit (new ones beyond the existing slots, up to 10 total photos per media group, chunk into groups of ≤10 if needed) are sent **after the description**, in the discussion group's comment thread in comments mode, else in the same chat as replies to the post. They are stored as "extra photo" messages and are themselves edited, added or deleted on later changes.
  - Fewer photos: delete the surplus album slot messages (never slot 0) and surplus extra-photo messages.
  - The listing now has no photos, but the post is an album: keep slot 0's old photo and only update the caption. Accept this limitation.
  - The listing was a text-only post and now has photos: send them as extra photos after the description.
- Telegram 400 "message is not modified" counts as success. All edits and deletes go through the existing paced `_call` (2 s gap, 429/5xx retries).
- Update the stored posted state only for what Telegram confirmed, so a failed update is retried next cycle.

### Listing gone
- Kleinanzeigen answers a deleted or unknown ad with **HTTP 301 to a category page** (verified 2026-12-02: `/s-anzeige/test/1000000001-217-4233` → 301 `/s-fahrraeder/sachsen/c217l3799`). Also treat 404/410 as gone. Check how the httpx client is configured (follow_redirects). Detection must distinguish "redirected away from `/s-anzeige/`" from a normal 200.
- On gone: prefix the caption / header with `❌ Nicht mehr verfügbar\n` (keep within the 1024 caption limit by trimming the title, like `build_caption`), stop watching the listing and stop tracking it. A listing that is gone while deleted for no longer matching is simply unwatched.

### No longer matching
- A watched, posted listing whose update no longer matches the search's match rule (`matches()`, including `private_only`): delete all its mapped messages (album slots, header, description chunks, extra photos), remove them from the map, and set `notified = False, matched = False` while keeping it watched.
- When a later recheck matches again, post it fresh through the normal `send_listing` path. It gets a new map and stays watched.

### Out of scope
- Non-hearted listings, legacy posts without a map, admin warning messages.
- `--once` dry run: no reaction polling and no edits. Printing what would be updated is fine.

## Acceptance criteria
- [x] Message map persisted for all three delivery modes, including resume after a partial send
- [x] Reactions (`message_reaction_count` in channels, `message_reaction` elsewhere) set/clear watched; all getUpdates calls use the full allowed_updates list
- [x] Watched listings are re-fetched every cycle, others are not
- [x] Title/price change → caption/header edited; description change → chunks edited/added/deleted
- [x] Photo changed in a slot → editMessageMedia; extra photos → sent after the description in the thread and tracked; removed photos → surplus messages deleted
- [x] Gone (301 away from listing / 404 / 410) → caption marked, tracking stops
- [x] No longer matches → all messages deleted, still watched; matches again → reposted
- [x] "message is not modified" treated as success; failed edits retried next cycle
- [x] Existing databases migrate in place (new tables/columns), no data loss
- [x] DESIGN.md and README updated (bot must be admin; reactions; what gets updated)
- [x] Tests pass with `-W error::DeprecationWarning`

## Comments

- Deviation: the map stores the exact sent text per message instead of hashes (simpler diffs).
- Unverified against the live Telegram API (only the fake): editMessageMedia caption/"not modified" behaviour, reaction delivery, deleting a channel post leaving its discussion-group forward.
- Follow-up fixes after code review (all test-first, in `tests/test_update.py`):
  1. `deleteMessage` "can't be deleted" is terminal: message edited best effort ("❌ Passt nicht mehr zum Filter" / "–" for a surplus chunk), dropped from the map, operation continues.
  2. `KaClient._get(listing=True)` checks for a challenge page before classifying a redirect away from `/s-anzeige/` as gone (Blocked wins).
  3. `notified` with an empty map: post state is reset (`clear_post`) before deciding; matching listings are posted fresh.
  4. Hearts are tracked per user / actor chat in new table `heart_users` (in-place migration); channels still use `message_reaction_count`.
  5. `poll_reactions` drains `getUpdates` (timeout 0) until empty.
  6. The offset advances only after an update was recorded; malformed updates are still skipped.
  7. Deleting a channel post (and surplus album slots) also deletes its known discussion-group forward; not-found / can't-be-deleted ignored.
  8. A partial send that stops matching has its mapped messages deleted and the post state cleared.
  9. New (requested): a description that needs more chunks than mapped deletes the extra photos, sends the new chunks, then re-sends the extras after them (photo diff applied to the re-sent set).
