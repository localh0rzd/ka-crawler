# 03: Toggles and choice buttons

**What to build:** On/off toggles on the card showing ✅/⬜ that flip and save in one press: Kleinanzeigen Private only, Backfill; mydealz Free only, Exclude local, Backfill. mydealz Types ▸: multi-select toggles Deal / Voucher / Discussion, refusing to untick the last one (toast), with [Default] clearing the key. The card edits in place after each press, with its one-line note. Spec decision 10 (on/off, types).

**Blocked by:** 01

**Status:** ready-for-agent

- [ ] Tests: each toggle flips the stored value and the card; types multi-select and last-one refusal; [Default] removes `types`; paused Watch stays paused
- [ ] README: toggles
- [ ] No deprecated libraries or APIs
