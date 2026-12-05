# Hearted items are copied to one Hearted chat and followed by item, not by Post

Updates to a Hearted Post were edits, and Telegram never notifies about an edit, so a price drop or a "reserved" went unnoticed in a busy, muted channel. Now a change that matters sends a Change notice, a new message. When a Hearted chat is set, a ❤ on a Post reposts the item in full there as its Hearted copy. The copy then owns following: it alone is edited, Change notices reply to it, and a 💩 on it stops following. The original gets a marker and is never touched again. Following belongs to the item within its Source (one copy, however many Watches posted it), and it outlives its Watch: it continues when the item stops matching or the Watch is paused or removed. So Kleinanzeigen re-checks Hearted listings on their own schedule, not only while their Watch is polled.

## Considered Options

- Change notices only, no second chat: rejected as the whole answer. Notices land in the muted Watch chats, where nothing rings. It remains the fallback while no Hearted chat is set.
- Move the Post (delete the original): rejected. Deletes fail for messages over 48 h old in groups and without the delete right in channels.
- Copy and keep both live: rejected. It doubles every edit against Telegram's rate limits, for nothing.
- Stop by un-hearting the original only: rejected. The original is deleted when the item stops matching, which would leave nothing to un-heart. A button on the copy is not possible on an album, so a 💩 reaction is the stop.
- Following tied to its Watch (paused → not re-checked, removed → forgotten), as before: rejected. That is exactly how updates went missing without anyone noticing.

## Consequences

- Hearted state moves from (watch, item) to (source, item). Existing hearts are merged by item.
- The Hearted chat's rights check must also confirm the bot can delete messages and that ❤ and 💩 are allowed reactions there.
- A Hearted item lives until 💩, un-hearting the original, or the item being gone (for mydealz: Expired for longer than `expired_watch_days`). Nothing else ends it, so a long list of forgotten Hearted items keeps costing requests.
- Supersedes decisions 10 and 11 of the Admin chat spec (removing or pausing a Watch stopped its Hearted re-checks).
