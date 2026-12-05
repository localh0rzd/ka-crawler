# 07: Adding a Watch from the Menu

**What to build:** [Add Watch] and `/add` without arguments → Source buttons → reply prompt for the name (unique in the Source) → Kleinanzeigen: reply prompt for the term → store the Watch paused with only those fields and open its card, noting "Paused until you start it." A paused Watch not yet seeded shows [▶ Start] instead of Resume, asking [Post current matches] / [Start silently]; it resumes with `backfill` set accordingly. `/add <source>` + YAML unchanged. Spec decision 13.

**Blocked by:** 02

**Status:** ready-for-agent

- [ ] Tests: both Sources end to end; duplicate name refused with fresh prompt; Watch stored paused and not polled; Start with posting posts current matches, Start silently records them; a Watch that was seeded shows Resume, not Start
- [ ] README: adding a Watch from the Menu
- [ ] No deprecated libraries or APIs
