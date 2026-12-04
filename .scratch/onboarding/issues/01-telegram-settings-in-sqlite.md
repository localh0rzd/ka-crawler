# 01: Admin chat and default chat live in SQLite; `config.yaml` optional

**What to build:** The Admin chat id and the default chat id are stored in the state file and read from there. `config.yaml` becomes optional: without it the process starts from `TELEGRAM_BOT_TOKEN` and the state file. `telegram.admin_chat_id` / `telegram.default_chat_id` in an existing file are imported once (when the database has none yet), in the same start-up import as the Source sections; later starts ignore them with a log warning naming them and one warning in the Admin chat. With no default chat set, Watches without `chat_id` post to the Admin chat. No claiming yet: a process without an Admin chat behaves as today without `admin_chat_id`. Spec decisions 1, 2 and 13; ADR 0003.

**Blocked by:** none

**Status:** ready-for-agent

- [ ] One parse path for chat ids (file, database, chat input), the same `ConfigError` messages
- [ ] Startup Telegram check reads chats from the database
- [ ] Tests: first start imports `telegram:` keys; later start ignores and warns; no file at all starts; Watch without `chat_id` and no default posts to the Admin chat, and follows the default once one is set; existing state files keep working
- [ ] `config.example.yaml`, README, `compose.example.yaml`: file optional, keys imported once
- [ ] No deprecated libraries or APIs
