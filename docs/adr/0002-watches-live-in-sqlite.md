# Watches and Source settings live in SQLite, edited from the Admin chat

To add, edit and remove Watches from the Admin chat without a restart, Watches and Source settings (on/off, mydealz intervals) moved from `config.yaml` into the SQLite state file, which is now their single source of truth. `config.yaml` keeps only the bot and chat ids (`telegram:`; since ADR 0003 these are in the database too and the file is optional). Watches still in `config.yaml` are imported once, when the database has none, and are ignored after that, with a warning. YAML stays the exchange format: the Admin chat imports and exports Watches in the same layout as the old config sections.

## Considered Options

- The bot rewrites `config.yaml`: rejected. The Docker setup mounts it read-only, and rewriting it loses the user's comments.
- YAML Watches read-only, chat-created Watches in the database: rejected. Two kinds of Watch that behave differently, and no single place to see them all.
- Re-import YAML on every start: rejected. A restart would silently undo chat edits.

## Consequences

- Telegram chat ids stay in the file, so a typo made in the chat can never lock the Admin chat out.
- A Watch's name is the key of all its state, so renaming is a dedicated operation that moves the state with it.
- The process runs with zero Sources enabled, and a dedicated listener long-polls `getUpdates` for commands and hearts instead of reading them at the start of each Source cycle.

_The "chat ids stay in the file" consequence is superseded by ADR 0003._

**Update (2026-12-08):** the config file was removed. The one-time import of the YAML Source sections, and the "ignored after the first start" warning, are gone; the process starts from `TELEGRAM_BOT_TOKEN` and the state file only. Watches and Source settings are managed from the Admin chat (menu, `/add`, `/edit`, `/import`, `/settings`); the YAML layout stays as the exchange format of `/import` and `/export`.
