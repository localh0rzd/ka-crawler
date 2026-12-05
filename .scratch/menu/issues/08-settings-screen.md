# 08: Source settings screen

**What to build:** Home [Settings] and `/settings` without arguments → Source buttons (only Sources with settings, i.e. mydealz) → a card listing `interval`, `recheck_interval`, `expired_watch_days` with value or default, each a reply-prompt button with [Clear]. Saved and applied exactly as `/settings` ("at its next cycle" / "when it starts"). `/settings <source> <YAML>` unchanged. Spec decision 14.

**Blocked by:** 02

**Status:** done

- [x] Tests: set and clear each setting; below-minimum value refused with fresh prompt; running vs. not running wording
- [x] README: settings from the Menu
- [x] No deprecated libraries or APIs
