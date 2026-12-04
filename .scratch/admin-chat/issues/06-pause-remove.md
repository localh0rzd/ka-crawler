# 06: Pause, resume and remove

**What to build:** Buttons on a shown Watch. Pause: the Watch is not polled and its Hearted Posts are not re-checked; state is kept; resume continues without re-seeding. Remove: asks Confirm / Cancel; on Confirm the Watch and its state (seen items, Message map rows, hearts, Source tables) are deleted, its Posts stay in their chats untouched; a later Watch with the same name is a first run. `/list` marks paused Watches. Spec decisions 10 and 11.

**Blocked by:** 04

**Status:** ready-for-agent

- [ ] Tests: paused Watch not polled and not re-checked, hearts on its Posts still recorded; resume does not re-seed; remove deletes all its state and no Telegram message; Cancel changes nothing
- [ ] README: pause, resume, remove
- [ ] No deprecated libraries or APIs
