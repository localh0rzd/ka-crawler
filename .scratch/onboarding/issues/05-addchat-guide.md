# 05: `/addchat` guide and `@username` / forwarded-post fallback

**What to build:** `/addchat` replies with step-by-step instructions: add the bot to the channel as admin with the needed rights, then to the channel's linked discussion group; with deep links `https://t.me/<bot>?startchannel&admin=post_messages+edit_messages+delete_messages` and `https://t.me/<bot>?startgroup`, and a note that the report from 04 follows automatically. Fallback: an `@username` or a forwarded channel post sent to the Admin chat is resolved via `getChat` and produces the same report as 04. Spec decision 10.

**Blocked by:** 04

**Status:** ready-for-agent

- [ ] Tests: `/addchat` text contains working deep links with the bot's username; `@username` and a forwarded channel post produce the report; an unknown username gives a clear error
- [ ] README: `/addchat`
- [ ] No deprecated libraries or APIs
