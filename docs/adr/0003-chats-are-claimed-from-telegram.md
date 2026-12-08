# The Admin chat is claimed with a Setup code; chat ids live in SQLite

Supersedes the "Telegram chat ids stay in the file" consequence of ADR 0002.

Onboarding should need no chat ids typed by hand. The Admin chat and the default chat moved from `config.yaml` into the SQLite state file. Whoever can read the process log can claim the Admin chat: any chat that writes to the bot gets a one-time Setup code logged, bound to that chat, and `/claim <code>` there makes it the Admin chat, moving it from the old one at once. Channels and groups become Known chats through the bot's own `my_chat_member` updates and are checked and chosen from the Admin chat. `config.yaml` is optional; its `telegram:` keys are imported once, like the Source sections.

## Considered Options

- Keep chat ids in the file (ADR 0002): rejected. It is the hardest part of setup, and the lock-out risk it guarded against is covered by the log-based Setup code.
- Claim once, with a `--reset-admin` flag or `/moveadmin` for recovery and moving: rejected. A code requested from the new chat covers first setup, recovery and moving with one mechanism.
- The old Admin chat confirms a move: rejected. Recovery is exactly the case where the old chat is unusable.
- Several Admin chats: rejected; one Admin chat, groups for several people.

## Consequences

- Access to the process log (`docker logs`, journal) is the root of trust. Codes are single-use, expire after an hour, are bound to the requesting chat and rate-limited.
- Strangers who write to the bot learn that it exists and cause a log line; nothing else.
- The bot token stays in the environment.

**Update (2026-12-08):** the config file was removed, so `config.yaml` and its one-time import of `telegram:` keys no longer exist. The Admin chat is only claimed with `/claim`, and the default chat is set from the Admin chat (`/chats`).
