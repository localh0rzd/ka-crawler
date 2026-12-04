# 03: The Orchestrator (`watcher`) running Kleinanzeigen as its first Source

**What to build:** `packages/watcher` with the command `watcher`. It loads one config (`telegram:`, optional `kleinanzeigen:`, later `mydealz:`), runs the startup Telegram check once over every Source's chats, opens the one state file and runs each configured Source in its own thread on its own schedule. It owns the single bot: all sends and edits go through it, and it reads hearts every cycle and hands them to the Sources. `--once [--source X]` dry-runs. The old top-level `searches:` config is rejected with an error showing the new layout. A crashed Source thread is logged, reported to the admin chat and restarted after a pause; block and layout warnings name the Source. Spec stories 1–12.

**Blocked by:** 02

**Status:** ready-for-agent

- [ ] Source interface: poll, re-check due Hearted items, dry run; Sources never call Telegram directly
- [ ] One thread per Source; Telegram calls serialised with the 2 s pacing shared by all Sources; SQLite connection per thread (WAL)
- [ ] Test with two fake Sources: a slow one does not delay the other's schedule; a crashing one is restarted and the other keeps running
- [ ] Config tests: missing sections, no Source at all, old ka layout, unknown keys
- [ ] Kleinanzeigen runs under `watcher` with the same behaviour; `ka-crawler` command removed
- [ ] systemd unit, Dockerfile, compose example and README renamed and updated
- [ ] README: the `watcher` command, the new config layout with a before/after for converting an old ka config, the one-bot setup, `--once [--source X]`, and the renamed systemd unit, Docker image and compose file
- [ ] No deprecated libraries or APIs
