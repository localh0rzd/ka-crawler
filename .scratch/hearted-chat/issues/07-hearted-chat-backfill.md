# 07: Setting or changing the Hearted chat copies what is already Hearted

**What to build:** Setting the Hearted chat for the first time, or changing it to another chat, copies every currently Hearted item into it, paced like any other send. The originals get their markers as in ticket 05 (spec decision 10). Copies left in a former Hearted chat are no longer edited, deleted or replied to. Unsetting the Hearted chat falls back to Change notices as replies to the originals (ticket 03). An item whose original was deleted is posted again in its Watch's chat at its next change.

**Blocked by:** 05 (Hearted copy)

**Status:** done

- [x] Setting the Hearted chat with N Hearted items sends N copies, paced, surviving a restart midway without duplicates
- [x] Changing the chat makes new copies there and leaves the old ones untouched from then on
- [x] Unsetting it sends later notices as replies to the originals
- [x] The Admin chat reply to setting or changing the chat says how many items will be copied
