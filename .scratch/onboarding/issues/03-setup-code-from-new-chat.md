# 03: Setup code requested from a new chat; claim moves the Admin chat

**What to build:** Any message (including `/start`) from a chat that is not the Admin chat logs a fresh Setup code bound to that chat: `Setup: chat "<title or name>" (id <id>) asked for access. Send /claim <code> there to make it the Admin chat.` The chat gets one neutral reply per code: "If you run this bot, the setup code is in its log. Send /claim <code> here." A code works only in the chat it was issued for; 1 hour, single-use. Rate limits: one code per chat per hour, at most 10 per hour overall; beyond that only a debug log, no reply. A claim while an Admin chat exists moves it at once; the old Admin chat gets "The Admin chat moved to <title>." (best effort). No `--reset-admin`, no `/moveadmin`. Spec decisions 4, 6, 7 and 8.

**Blocked by:** 02

**Status:** done

- [x] Tests: code bound to its chat (rejected elsewhere); both rate limits; claim moves the Admin chat and notifies the old one; a failing notification does not undo the move; the old chat is ignored afterwards
- [x] README: recovery and moving the Admin chat to a group
- [x] No deprecated libraries or APIs

## Comments

- Review fix: in a group only a bot command (text starting with `/`) asks for a Setup code; ordinary group messages are ignored silently (debug log only, no reply, no use of the 10-per-hour budget). Private chats still ask with any message.
