# ka-crawler

Kleinanzeigen search watcher with Telegram notifications. Design: see `DESIGN.md`.

## Model usage

- **Implementation** work (writing/changing code, e.g. `/implement`, `/tdd`): run with **Sonnet** at **medium** effort. When delegating to a subagent, pass `model: sonnet`, `effort: medium`.
- **Review** work (e.g. `/code-review`): run with **Opus** at **medium** effort. When delegating to a subagent, pass `model: opus`, `effort: medium`.

## Agent skills

### Issue tracker

Issues and specs live as local markdown files under `.scratch/<feature>/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`), recorded as a `Status:` line in each issue file. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `CONTEXT.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
