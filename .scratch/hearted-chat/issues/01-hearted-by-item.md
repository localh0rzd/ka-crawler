# 01: Hearted belongs to the item, not the Post

**What to build:** Make Hearted a property of the item within its Source (source, item id) instead of one Post (source, Watch, item id), on Kleinanzeigen and mydealz. This is the prefactor for the Hearted chat (spec decision 5, ADR 0004). An item that two Watches posted is re-checked once, not once per Watch. It stops being followed only when no Post of the item carries a ❤ any more. Existing hearts are merged by item when the state file is opened, the same way as earlier in-place migrations. Without a Hearted chat, every Post of the item is still edited as today. The start-of-run resync of hearts against the Message map works on the item level too.

**Blocked by:** None (can start immediately)

**Status:** done

- [x] A Kleinanzeigen listing hearted in two Watches is fetched once per re-check, and both Posts are brought up to date
- [x] Un-hearting one of the two Posts keeps the item Hearted; un-hearting the last one stops it
- [x] Same for a mydealz Thread posted by two Watches
- [x] An existing state file with per-Watch hearts opens with one Hearted entry per item, nothing lost
- [x] The start-of-run resync agrees with the Message map at item level
- [x] Renaming and removing a Watch keep working (hearts no longer carry the Watch name where they no longer need to)
- [x] `DESIGN.md` "Keeping posts up to date" says hearts belong to the item
