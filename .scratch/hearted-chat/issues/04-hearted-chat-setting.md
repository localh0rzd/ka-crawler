# 04: Hearted chat setting

**What to build:** You can choose the one optional **Hearted chat** in the Admin chat (spec decision 3), the same way as the default chat: from the Menu Settings and with a command. The candidates are the Known chats whose check passed, and it can be unset again. Its rights check also requires the delete right and that ❤ and 💩 are allowed reactions there. A Known chat failing those extra checks cannot be chosen, and its report says why. When the Hearted chat becomes unusable, the Admin chat gets a warning, and the chat-in-use refusals (Forget / ignore a Known chat) count it as in use. Nothing is posted to it yet.

**Blocked by:** None (can start immediately)

**Status:** done

- [x] The Hearted chat can be set to a usable Known chat and unset, from the Menu and by command, and the current choice is shown
- [x] A channel without the delete right, or without ❤ or 💩 allowed, is refused with the reason
- [x] A Hearted chat that loses its rights warns in the Admin chat
- [x] Forgetting or leaving the Hearted chat is refused while it is set
- [x] `README.md` explains setting up the Hearted chat (rights, allowed reactions, mute the Watch chats instead)
