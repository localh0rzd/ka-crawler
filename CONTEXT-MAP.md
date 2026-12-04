# Context Map

## Contexts

- [Telegram posting](./packages/tgpost/CONTEXT.md): turns a Post into Telegram messages and keeps Hearted Posts up to date
- [Watch config](./packages/watchconfig/CONTEXT.md): the config parts every Source shares (match rule, chat ids, config errors)
- [Kleinanzeigen watcher](./packages/ka_crawler/CONTEXT.md): the Kleinanzeigen Source (see `DESIGN.md`)
- [mydealz watcher](./packages/md_crawler/CONTEXT.md): the mydealz Source

## Language shared across contexts

**Source**:
One watched website (Kleinanzeigen, mydealz) and the code that polls it, matches its items and builds Posts. A Source never talks to Telegram itself.
_Avoid_: crawler, scraper, plugin

**Orchestrator**:
The single running process. It runs every configured Source on its own schedule and owns the one Telegram bot: sending Posts, reading hearts, editing Posts.

## Relationships

- **Orchestrator → Source**: asks a Source to poll, receives Posts keyed by (source, watch name, item id), and asks it to re-check Hearted items when they are due.
- **Source → Watch config**: every Source parses its Watches' shared parts (match rule, chat id) with it and raises its `ConfigError`; Sources never depend on each other.
- **Orchestrator → Telegram posting**: hands Posts over for sending or editing; reads hearts from it.
