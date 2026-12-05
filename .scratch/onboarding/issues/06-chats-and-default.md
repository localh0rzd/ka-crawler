# 06: `/chats`, default chat buttons

**What to build:** `/chats` lists Known chats with title, kind, rights status, linked group and the Watches that use them (plus which is the default); buttons [Set default] and [Forget]. [Use as default chat] (04) and [Set default] store the default chat; Watches without `chat_id` follow it at their next cycle (live apply as in admin-chat ticket 04). Only usable chats (checks passed) can become the default. [Forget] is refused, naming the Watches, while a Watch or the default uses the chat; otherwise it forgets the chat (the bot stays in it). Spec decisions 13 and 15.

**Blocked by:** 04

**Status:** done

- [x] Tests: set default takes effect next cycle; unusable chat cannot become default; forget refused while in use; forget of an unused chat
- [x] `/export` and `/import` unaffected (default chat is not part of the Source sections)
- [x] README: `/chats`
- [x] No deprecated libraries or APIs

## Comments

- Review fix: `users_of` counts Watches of every Source, enabled or not (paused too), so such a chat can't be forgotten/ignored and `/chats` lists its users.
