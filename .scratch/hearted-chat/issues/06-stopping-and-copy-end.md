# 06: Stopping and the end of a copy

**What to build:** Following an item that has a Hearted copy stops in either of two ways (spec decisions 6 and 7): a 💔 on any message of the copy (in a channel, a 💔 count above 0), or removing the ❤ from the original while the original exists. Stopping deletes the copy. If it cannot be deleted, it is edited to `✖ Nicht mehr verfolgt` and dropped from the Message map. A gone item's copy is not deleted: it stays, marked `❌ Nicht mehr verfügbar`, with a Change notice, and following ends. Hearting the original again after a stop starts afresh with a new copy, and so does hearting an original whose copy was deleted by hand.

**Blocked by:** 05 (Hearted copy)

**Status:** done

- [x] A 💔 on the copy (channel count and per-user group reactions) stops following and deletes the copy
- [x] Un-hearting the original stops following and deletes the copy
- [x] An undeletable copy is marked instead and no longer touched
- [x] A gone item's copy stays, marked, with a notice
- [x] Re-hearting after a stop makes a new copy; the old one is not reused
- [x] `DESIGN.md` and `README.md` describe how to stop following
