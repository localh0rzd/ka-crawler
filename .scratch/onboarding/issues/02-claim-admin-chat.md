# 02: Claim the Admin chat with a Setup code (tracer bullet)

**What to build:** While no Admin chat is set, each start generates a random Setup code (memory only, 1 hour, single-use) and logs it at WARNING with the bot's username: `Setup: send /claim <code> to @<bot> in the chat that should become the Admin chat`. `/claim <code>` (also `/claim@<bot> <code>` in a group) from a private chat or group makes that chat the Admin chat, stored as in 01, and the bot answers with a welcome and `/help`. Channels cannot claim. A wrong or expired code gets no reply. The listener must read updates from every chat while no Admin chat exists. Spec decisions 3 and 5.

**Blocked by:** 01

**Status:** ready-for-agent

- [ ] Codes come from `secrets`, are compared in constant time, and never appear in a Telegram message
- [ ] Tests: fresh install claims from a private chat and from a group; wrong code no reply and no change; expired and second use rejected; a channel post cannot claim; after a claim, commands from the chat work and other chats are ignored as before
- [ ] README: new setup steps (token, start, write to the bot, `/claim` the code from `docker logs`)
- [ ] No deprecated libraries or APIs
