# Spec: onboarding and chat setup entirely from Telegram

Status: ready-for-agent

Design agreed with the user on 2026-12-04 (grilling, Q1–Q18). Vocabulary: `CONTEXT-MAP.md` (**Admin chat**, **Setup code**, **Known chat**, **Watch**, **Source**, **Orchestrator**). Builds on `.scratch/admin-chat/spec.md`. Architecture decision: `docs/adr/0003-chats-are-claimed-from-telegram.md` (supersedes the "chat ids stay in the file" part of ADR 0002).

## Problem Statement

Setting up the bot means finding numeric chat ids (my private chat, a channel, its discussion group) and typing them into `config.yaml`, then restarting. Adding the bot to a channel and its discussion group with the right rights is trial and error, and mistakes only show up as a failed startup check. I want to authenticate myself against the bot with a setup code from its log, have it use that chat as the Admin chat, and set up channels and discussion groups with step-by-step guidance in Telegram, with no YAML at all.

## Solution

A fresh install needs only `TELEGRAM_BOT_TOKEN` and the state volume. Whenever a chat that is not the Admin chat writes to the bot, the process logs a one-time **Setup code** bound to that chat; sending `/claim <code>` there makes it the Admin chat. The bot learns about channels and groups from its own `my_chat_member` updates, checks its rights there (including the channel's linked discussion group), and reports to the Admin chat with buttons. Chats it knows are **Known chats**, managed with `/chats` and picked per Watch with a button.

## Decisions

1. **No config file needed (Q1).** `config.yaml` is optional. Without it the process starts with the token from the env and the state file. An existing file keeps working: its Source sections are imported once (as today).
2. **`telegram:` keys are imported once (Q5).** `admin_chat_id` and `default_chat_id` in an existing file are imported into the database once, when the database has no Admin chat / default chat yet, like the Source sections. Later starts ignore them with a log warning naming them, and one warning in the Admin chat. The Admin chat and the default chat live in SQLite only.
3. **Setup code at start (Q2).** While no Admin chat is set, each start generates a random code, kept in memory only, and logs it at WARNING: `Setup: send /claim 7F3K-92QD to @<bot> in the chat that should become the Admin chat`. Valid for 1 hour, single-use; restart for a new one. A wrong code gets no reply.
4. **Setup code on request from any new chat (Q2, Q7).** Any message (including `/start`) from a chat that is not the Admin chat logs a fresh code bound to that chat: `Setup: chat "<title or name>" (id <id>) asked for access. Send /claim 4HQ2-K81M there to make it the Admin chat.` The code works only in the chat that requested it. Valid 1 hour, single-use. Rate limits: at most one code per chat per hour, at most 10 codes per hour overall; requests beyond that are logged at debug only. This is also the recovery path when the Admin chat is unusable.
5. **What can be the Admin chat (Q3).** A private chat with the bot or a group (`/claim@<bot> <code>`). Not a channel.
6. **Claim moves the Admin chat at once (Q8).** A successful claim while an Admin chat exists switches immediately; the old Admin chat gets "The Admin chat moved to <title>." (best effort). Only one Admin chat at a time. Access to the process log counts as trust.
7. **Reply to strangers (Q9).** A chat that is not the Admin chat gets one neutral reply per code issued: "If you run this bot, the setup code is in its log. Send /claim <code> here." Nothing else is answered.
8. **No other recovery or move command (Q10).** No `--reset-admin` flag and no `/moveadmin`: writing from the new chat and `/claim` is the one mechanism.
9. **Known chats from `my_chat_member` (Q6).** When the bot is added to a channel or group, or its rights there change, the Admin chat gets a report: chat title and kind, the bot's status and rights (channel: admin with "Post messages", "Edit messages", "Delete messages"; group: may send messages), and for a channel its linked discussion group with the bot's status there. Buttons: [Use as default chat] [Remember] [Ignore]. The report message is edited in place when later updates change the picture.
10. **Guidance (Q6).** `/addchat` replies with step-by-step instructions to add the bot to a channel (as admin, with the needed rights) and to its linked discussion group, with deep links (`https://t.me/<bot>?startchannel&admin=post_messages+edit_messages+delete_messages`, `https://t.me/<bot>?startgroup`). Fallback: an `@username` or a forwarded channel post pasted into the Admin chat is resolved (`getChat`) and reported the same way.
11. **A chat is usable only when its checks pass (Q12).** The checks are those of today's startup Telegram check (one posting mode per chat; a channel with a linked group needs the bot to be able to write in the group). Until they pass, the report lists what to fix and the chat cannot be chosen as a target; [Use as default chat] / [Remember] are offered once it passes.
12. **Unexpected chats (Q13).** [Ignore] asks Confirm / Cancel, then the bot leaves the chat and forgets it.
13. **Default chat (Q11).** If no default chat is set, Watches without `chat_id` post to the Admin chat. Once a default chat is set, they post there. `default_chat_id` is a stored setting, changed via [Use as default chat] / `/chats`.
14. **Watch chat selection (Q14).** Watch YAML keeps a numeric `chat_id` (export/import stay stable); `/add` and `/edit` also accept an `@username`, resolved to the numeric id on save. A shown Watch has a [Change chat] button listing usable Known chats by title (plus "default"). `/list` and the shown Watch show chat titles instead of ids.
15. **`/chats` (Q15).** Lists Known chats with title, kind, rights status, linked group and the Watches that use them; buttons [Set default] and [Forget]. Forgetting a chat that a Watch (or the default) uses is refused, naming those Watches.
16. **Bot removed or rights dropped (Q16).** A `my_chat_member` update that makes a chat in use unusable warns the Admin chat at once: "Removed from <title>: Watches a, b can't post", with what to fix. No auto-pause; sends keep failing and being logged as today.
17. **Private chats as targets (Q17).** Out of scope, except the Admin chat itself (decision 13).

## Docs to update during implementation

- `README.md`: setup becomes "set `TELEGRAM_BOT_TOKEN`, start, write to the bot, `/claim` the code from the log"; `/addchat`, `/chats`, the chat report, [Change chat]; recovery via a new chat; `config.yaml` optional.
- `config.example.yaml`: `telegram:` keys "imported once into the database", the whole file optional.
- `DESIGN.md`, `CONTEXT-MAP.md` (Setup code, Known chat), ADR 0003.
- `compose.example.yaml` / Docker notes: no config mount needed on a fresh install.

## Out of scope

- Setting the bot token from Telegram.
- Several Admin chats or per-user permissions.
- Posting to private chats other than the Admin chat.
- Auto-pausing Watches whose chat became unusable.
