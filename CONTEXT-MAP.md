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

**Watch**:
A named set of filter rules plus a target chat, belonging to one Source. On Kleinanzeigen a Watch is configured under `searches:` and may be called a "search" there; everywhere else, including the Admin chat, it is a Watch.
_Avoid_: search (outside Kleinanzeigen), filter, alert

**Admin chat**:
The one Telegram chat that receives warnings and from which Watches and Source settings are added, edited, removed, imported and exported. Anyone in it may change them. It is a private chat with the bot or a group, set by claiming it with a Setup code.

**Menu**:
The button-driven way to work the Admin chat: one message whose inline buttons lead from Home to a Watch and a single field, rewritten in place on every press. Free-text values are given by answering the bot's prompt. Everything the YAML commands can change, the Menu can change too.
_Avoid_: keyboard, wizard, panel

**Setup code**:
A one-time code the process writes to its log when a chat that is not the Admin chat writes to the bot (or at start while there is no Admin chat). `/claim <code>` in that chat makes it the Admin chat. Bound to that chat, single-use, valid for an hour.
_Avoid_: token (that is the bot token), password, PIN

**Known chat**:
A channel or group the bot was added to and reported to the Admin chat, with the result of its rights check (for a channel, including its linked discussion group). Stored when first reported, from the bot's `my_chat_member` updates; its report message in the Admin chat is edited in place. A stored check made by an older version of the bot is redone at the next start. Only a Known chat whose check passed can be the default chat.
_Avoid_: target, destination

**Orchestrator**:
The single running process. It runs every configured Source on its own schedule and owns the one Telegram bot: sending Posts, reading hearts, editing Posts.

## Relationships

- **Orchestrator → Source**: asks a Source to poll, receives Posts keyed by (source, watch name, item id), and asks it to re-check Hearted items when they are due.
- **Source → Watch config**: every Source parses its Watches' shared parts (match rule, chat id) with it and raises its `ConfigError`; Sources never depend on each other.
- **Orchestrator → Telegram posting**: hands Posts over for sending or editing; reads hearts from it.
