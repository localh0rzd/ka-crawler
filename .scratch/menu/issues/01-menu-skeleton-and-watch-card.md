# 01: Menu skeleton, Watches screen and Watch card

**What to build:** `/menu` and `/start` send Home ([Watches] [Add Watch] [Chats] [Settings]); presses edit that one message in place, with ⬅ Back on every lower screen. [Watches] → one flat list of every Watch, tagged by Source (`KA · Rennrad`, `md · Kaffee`), grouped by Source, paused marked ⏸, paged 20 at a time → Watch card. The card text lists every field of the Source with its value, "—" or "(default)", the chat title and paused state. Card buttons in this slice: Pause/Resume, Post current matches, Change chat (existing flow), More ▸ (a screen with Edit as YAML and Remove with its existing Confirm/Cancel, ⬅ back to the card); field buttons are added by later tickets. Every press re-reads the Watch; a removed or renamed Watch shows "This Watch no longer exists." with [⬅ Watches]. `/list` opens the Watches screen; `/edit` without a name opens it; `/edit <name>` (no YAML) opens the card; [Chats] opens the `/chats` report. Register the command list with `setMyCommands` scoped to the Admin chat (re-register and delete the old one when the Admin chat moves). Spec decisions 2, 3, 7, 8, 9 (layout), 15.

**Blocked by:** none

**Status:** ready-for-agent

- [ ] Tests: Home → Watches → card → More → Back round trip edits one message; flat list shows both Sources with tags and pages past 20; card shows every field incl. unset/default; stale token after remove/rename; `/edit` without and with name; `/list` alias; `setMyCommands` called with the Admin chat scope and in the spec's order, and moved on claim
- [ ] Existing `/edit <name>` + YAML, `/list` button tests still pass
- [ ] README: `/menu`, the Watch card
- [ ] No deprecated libraries or APIs
