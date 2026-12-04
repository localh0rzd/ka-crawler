# 04: Live apply, Source on/off, `/settings`, zero Sources

**What to build:** The Orchestrator notices changes to a Source's Watches or settings and applies them at that Source's next cycle, never mid-cycle or mid-send (e.g. the session reloads its Watches before `poll`). Source on/off buttons (in `/list`) start a Source's thread or stop it after its current cycle. `/settings <source>` replies with the current settings as YAML and accepts a YAML block to change them, validated by the existing parser. The process runs with zero enabled Sources and only listens to the Admin chat. Spec decisions 1, 4 and 7.

**Blocked by:** 02

**Status:** ready-for-agent

- [ ] Tests: settings change takes effect next cycle; switching a Source off lets the running cycle finish; on starts it (running its `prepare`); zero Sources at startup is fine
- [ ] Startup Telegram check still covers every chat in use; chats used later are checked when added (see 05)
- [ ] README: Source on/off and `/settings`; DESIGN.md: "config changes require a restart" now only for `telegram:`
- [ ] No deprecated libraries or APIs
