# Monorepo, one Orchestrator process, shared Telegram posting package

Adding the mydealz watcher, we moved ka-crawler into a uv workspace: `tgpost` (all Telegram code: sending, Comments mode, Message map, hearts, editing Posts, startup check), one package per Source (`ka_crawler`, `md_crawler`), and one Orchestrator process that runs all Sources and owns the single bot. The Kleinanzeigen notifier was ~800 lines of hard-won Telegram edge cases, and copying it would have meant fixing every bug twice. One process is required, not just convenient: `getUpdates` consumes what it reads, so two processes on one bot would each miss the other's hearts, and one process also keeps the Telegram send pacing global.

Shared Source config (the match rule, chat ids, config errors and their validation helpers) lives in a small `watchconfig` package, so Sources never depend on each other: both `ka_crawler` and `md_crawler` use it, and the Orchestrator catches its one `ConfigError` from either.

Shared runtime helpers have one home each: `tgpost` owns the Telegram side, including the hourly-rate-limited admin warning (`AdminWarner`); a Source's back-off after a block is that Source's own policy and lives in its package (`ka_crawler` backs off per search, `md_crawler` per Source), because the Orchestrator only schedules and Sources must not depend on it.

## Considered Options

- Copy and trim the notifier into a separate md-crawler repo: rejected, the copies would drift.
- Three separate repos with a git dependency: rejected, Docker builds would need access to the other repo.
- Two processes with two bots: rejected in favour of one Orchestrator, so there is one bot, one config and one place that handles hearts.
