# 03: Match reason lines on the Hearted copy

**What to build:** The Hearted copy names every Watch it came from. It shows one Match reason line per Watch the item still matches: `🎯 <Watch>: …` (spec decision 9). When a re-check finds the item no longer matches one of those Watches, that Watch's line is removed from the copy. It stays a copy, as in hearted-chat decision 8. A copy for a single Watch shows the plain `🎯 Treffer: …` line, like the original. Both Sources.

**Blocked by:** 01, 02, `.scratch/hearted-chat/issues/05-hearted-copy.md`

**Status:** done

- [x] A copy of an item from Watches A and B shows `🎯 A: …` and `🎯 B: …`, each with that Watch's hits
- [x] A copy from one Watch shows `🎯 Treffer: …`, the same as the original
- [x] After the item stops matching A, A's line is gone from the copy and B's remains. If it matches no Watch, the copy has no Match reason
- [x] A Watch with an empty Match rule contributes no line
- [x] Many Watches near the caption limit shorten the Match reason lines, never the base caption
