# 10: "Post current matches" shows its progress

**What to build:** Pressing "Post current matches" (button of `/add`, `/edit` and the Menu card) answers with a status message in the Admin chat that the Source edits in place while it works: "waiting for the next cycle", "reading result pages (2/5)" (mydealz: no page total), "checking listings 14/52 · 3 posted", and "done — 52 checked, 5 posted". A pass that stops early (block, failed send, shutdown, error) says where, and the same message goes on at the next cycle. Pressing twice leaves the newest status message as the one that counts and marks the older one superseded. Edits are throttled (one per 3 s per message; a new phase and the end are shown at once) and a failed edit never breaks a cycle. Paused Watch / Source not running keep their plain reply; a dry run reports nothing. Builds on ticket 09.

**Blocked by:** 09

**Status:** done

- [x] Tests: queued message sent with the press and handed to the Source; edited through reading, checking and done with the right counts (Kleinanzeigen and mydealz cycles, watcher text); throttling and phase changes; an interrupted pass reports and stays pending; the second press supersedes the first; a rename moves the target and a removal drops it; a failed or gone edit is swallowed; dry run untouched
- [x] README: the status message
- [x] No deprecated libraries or APIs
