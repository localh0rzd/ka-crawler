# 02: Reply prompts, single-value fields, Name

**What to build:** The ForceReply prompt mechanism: a prompt naming the field and its current value, with an inline [Cancel]; pending prompts in memory keyed by prompt message id, expiring after 1 hour or on restart; the listener routes a reply to a pending prompt to its handler (today `handle_message` ignores anything that is not a command); `/cancel` drops all pending prompts; in a private Admin chat a plain non-command message answers the newest pending prompt (in a group only replies count); a reply to an unknown/expired prompt gets "That prompt expired; open the field again from /menu." Accepted reply: validate with `check_section`, save, `control.changed` (Reseed for `fetch_keys`), delete the prompt and the old card, try to delete the reply, send the fresh card at the bottom with a one-line note. Invalid reply: the `ConfigError` text and a fresh prompt (old prompt deleted), nothing saved. Fields in this slice: Kleinanzeigen Term, Match ▸ screen with Regex / Price min / Price max, mydealz Min temperature, and Name (same semantics as `/rename`). Optional fields get [Clear]; empty `match` / `price` blocks are removed. Spec decisions 4, 5, 6, 9 (Match screen), 10 (single values, Name, Clear).

**Blocked by:** 01

**Status:** ready-for-agent

- [ ] Tests: reply to prompt saves and re-sends card; term change reseeds silently, regex change does not; invalid regex / negative price → error + new prompt, nothing saved; expired and unknown prompt replies; `/cancel`; [Cancel]; plain text in a group Admin chat still ignored, and in a private one ignored when no prompt is pending but taken as the answer when one is; Name rename keeps state and refuses a duplicate; Clear removes the key and empty blocks; group: reply from another member accepted
- [ ] README: replying to prompts, `/cancel`
- [ ] No deprecated libraries or APIs
