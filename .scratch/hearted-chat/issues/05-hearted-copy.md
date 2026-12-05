# 05: Hearted copy

**What to build:** With a Hearted chat set, hearting a Post reposts its item there in full as its **Hearted copy** (spec decisions 4 and 5): the same Post layout, Comments mode supported, naming the Source and every Watch it came from. From then on the copy is the only one edited, and Change notices reply to it in the Hearted chat itself (in Comments mode, in the channel, not the discussion group). The original gets a one-time `❤ → Merkliste` marker linking to the copy (best effort) and is never edited again. Hearting a Post of the same item from another Watch only marks that Post with a link to the existing copy and adds the Watch to the copy. An item that no longer matches keeps its copy (the original is deleted as today). Without a Hearted chat, behaviour is unchanged from ticket 03.

**Blocked by:** 01 (Hearted belongs to the item, not the Post), 03 (Change notices), 04 (Hearted chat setting)

**Status:** done

- [x] Hearting a Post with a Hearted chat set sends one full copy there; photos, description and Comments mode all work
- [x] The original gets the marker with a working link to the copy and is not edited afterwards
- [x] A changed item edits the copy, and a Change notice replies to the copy in the channel, not in the comments
- [x] Hearting a second Watch's Post of the same item makes no second copy; the copy names both Watches
- [x] An item that stops matching keeps its copy, which goes on being updated
- [x] A crash mid-copy does not lead to a second copy or a lost one on restart
- [x] `DESIGN.md` describes the Hearted copy
