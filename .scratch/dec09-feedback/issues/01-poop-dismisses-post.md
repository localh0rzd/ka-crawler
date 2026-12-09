# 01: A 💩 on a Post dismisses it

**What to build:** A 💩 reaction on a Watch's own Post (channel count or a user's reaction; on any message of it, including the discussion forward and description comments) deletes the whole Post and dismisses the item for that Watch: it is never posted, rechecked or edited again. Hearts are cleared and the Hearted copy is stopped when no Post of the item stays hearted. A 💩 on a Hearted copy still only stops following. Other Watches' Posts of the item are untouched. The Poster records the intent in the `dismissed` table; the Source's turn deletes later through the hub (undeletable messages get a marker). Old state files gain the table in place.

**Status:** done

- [x] Tests: `packages/tgpost/tests/test_dismiss.py`, `packages/ka_crawler/tests/test_dismiss.py`, `packages/md_crawler/tests/test_dismiss.py`, `packages/watcher/tests/test_hub.py`
- [x] Docs: DESIGN.md (💩 to dismiss), tgpost CONTEXT.md (Dismissed), README (Hearts)
- [x] Rights check: no change (Hearted checks already cover delete right and 💩); `CHECK_VERSION` unchanged
- [x] No deprecated libraries or APIs

## Notes (review fixes)

- A heart on a dismissed Post is ignored; finishing a dismissal reports an item that is no longer hearted and stops its copy.
- A channel 💩 dismisses only on a rise of its total (`messages.poo_seen`; NULL for rows from before the column is read as 0: the first 💩 on an old Post dismisses). A count on the unmapped discussion forward still dismisses on any 💩 total above 0.
- `forget_watch` keeps pending dismissals: the Post and its messages move under the removed-Watch name and the Source deletes it; finished rows are dropped.
- `TelegramHub.end_dismissed` takes the lock per Post (`Poster.end_dismissed(source, only)`).
- A dismissal wakes the owning Source's thread (`Poster.on_dismissed` → hub → `Orchestrator._source_dismissed`); `_serve` runs `end_dismissed` on every loop pass before the due check, so the delete does not wait for the poll interval. A Source without a thread is started through `changed`.
