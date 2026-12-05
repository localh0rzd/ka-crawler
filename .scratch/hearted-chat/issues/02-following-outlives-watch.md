# 02: Following outlives its Watch

**What to build:** A Hearted item stays followed whatever happens to its Watch (spec decisions 8 and 9). Kleinanzeigen gets a `hearted_interval` Source setting (default: `interval`) on the Settings screen and in `/settings`. Hearted listings are re-checked on it, separately from their Watch's poll. A listing the results page already brought along is not fetched twice in that cycle. Pausing a Watch does not pause its Hearted items on either Source. Removing a Watch keeps its Hearted items followed: the removal confirmation says how many ("3 Hearted items stay followed"), and they go on being re-checked and their Posts edited. For an item whose Watch was removed, "no longer matching" is not judged any more. This supersedes decisions 10 and 11 of `.scratch/admin-chat/spec.md` for Hearted items.

**Blocked by:** 01 (Hearted belongs to the item, not the Post)

**Status:** done

- [x] `hearted_interval` can be set and cleared from the Menu Settings screen and `/settings kleinanzeigen`, and it defaults to `interval`
- [x] A Hearted Kleinanzeigen listing is re-checked on `hearted_interval` even when its Watch is not due
- [x] A Hearted item of a paused Watch is still re-checked and its Post edited (both Sources)
- [x] Removing a Watch with Hearted items names their count in the confirmation and keeps them followed
- [x] A Hearted item whose Watch was removed is edited when it changes but never deleted for not matching
- [x] `DESIGN.md` and `README.md` (settings) are updated
