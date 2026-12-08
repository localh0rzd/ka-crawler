# 09: Menu cleanup, one live message and a Home button

**What to build:** The Menu "feels rough": obsolete messages stay and there is no quick way back. (A) Exactly one live Menu message in the Admin chat (tracked in the shared prompt state; a new one deletes the old, else strips its keyboard). (B) The commands that open the Menu and /cancel are deleted. (C) Chat, Remove, Edit as YAML, the Source switch and the Hearted refusal become in-place Menu screens; invalid buttons answer with a toast; legacy callbacks keep working. (D) Prompt hygiene: invalid and expired replies deleted, expired prompt messages swept, a reply to an unknown prompt opens Home with the sentence, Cancel under location suggestions returns to the card, `/cancel` says "Nothing is waiting" only when idle. (E) One footer helper: [⬅ Back], [↩ Card] when deeper, [🏠 Menu]. (F) An informative Home: a line per Source, the default and Hearted chats.

**Blocked by:** 01, 02, 07, 08

**Status:** done

- [x] Tests: `packages/watcher/tests/test_menu_cleanup.py`; existing tests updated for footers, in-place edits and toasts
- [x] README: Menu section
- [x] No deprecated libraries or APIs
