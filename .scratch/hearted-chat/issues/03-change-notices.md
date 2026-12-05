# 03: Change notices, as replies to the original

**What to build:** Edits never notify, so changes that matter on a Hearted item send a **Change notice** (spec decisions 1 and 2, mydealz part of 7). A re-check that finds any of the following sends one new message, replying to the item's original Post in its chat, that opens with the title and lists every such change:
- price, in either direction (`💶 120 € → 90 €`)
- reserved (Kleinanzeigen) or Expired (mydealz) turning on or off (`⏳ Reserviert`, `✅ wieder verfügbar`)
- gone (`❌ Nicht mehr verfügbar`)

Each Source decides which of its changes count. Title, description, photo, location and Temperature changes stay silent edits. If the original was deleted because the item no longer matched, the item is posted again in its Watch's chat first, and the notice replies to that. For mydealz, a Thread Expired for longer than `expired_watch_days` counts as gone: notice, ❌ marker, following ends.

**Blocked by:** 01 (Hearted belongs to the item, not the Post)

**Status:** done

- [x] A price drop on a Hearted listing sends one reply to its Post naming old and new price; the Post is edited as before
- [x] Price and reserved changing in the same re-check give one notice listing both
- [x] A description-only or photo-only change sends no notice
- [x] A mydealz Thread becoming Expired, and becoming available again, each send a notice; Temperature changes never do
- [x] Gone sends a notice and ends following, on both Sources (mydealz: deleted, or Expired past `expired_watch_days`)
- [x] A Hearted item whose Post was deleted for not matching is posted again before its notice
- [x] No notice is sent for the first re-check after a restart unless something really changed since the last notice
- [x] `DESIGN.md` describes Change notices
