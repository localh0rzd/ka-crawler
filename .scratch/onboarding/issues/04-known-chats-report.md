# 04: Known chats from `my_chat_member`, with a live rights report

**What to build:** The listener adds `my_chat_member` to `allowed_updates` (keeping the list identical for every `getUpdates` call). When the bot is added to a channel or group, or its status or rights there change, the Admin chat gets a report: title and kind; the bot's status and rights (channel: admin with "Post messages", "Edit messages", "Delete messages"; group: may send); for a channel the linked discussion group (`getChat` `linked_chat_id`) and the bot's status there. The checks are those of today's startup Telegram check (`tgpost/check.py`), reused, not copied. Until they pass the report lists what to fix; once they pass it offers [Use as default chat] [Remember]. [Ignore] asks Confirm / Cancel, then the bot leaves the chat. The report message is edited in place on later updates for the same chat (including the discussion group being added). Known chats (id, kind, title, linked group, last check result) are stored in SQLite. If the bot is removed from, or loses rights in, a chat a Watch or the default uses, the Admin chat is warned at once naming those Watches; no auto-pause. Spec decisions 9, 11, 12 and 16.

**Blocked by:** 02

**Status:** done

- [x] Tests (fake Telegram world): channel without rights → what to fix; rights granted → report edited, buttons offered; linked group missing the bot → listed; Ignore → Confirm → `leaveChat`; Cancel changes nothing; removal from a chat in use warns with the Watch names
- [x] README: the chat report and what each line means
- [x] No deprecated libraries or APIs

## Comments

- Review fix: [Ignore] is refused (at the press and at Confirm) while a Watch or the default chat uses the chat, as [Forget] is. A chat the bot is added to before the first claim is now stored, and reported to the new Admin chat right after the claim (private chats never). The removal warning also counts Watches of switched-off Sources.
