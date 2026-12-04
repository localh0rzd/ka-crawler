# 07: `/rename <old> <new>`

**What to build:** Renames a Watch within its Source and moves all its state in one transaction: Source tables (seen items, hearted), Post keys in `posts`, `messages`, `forwards`, `heart_users`. The new name must be valid and unused in that Source. Hearted Posts keep being re-checked and edited under the new name. Spec decision 9.

**Blocked by:** 04

**Status:** ready-for-agent

- [ ] Test: after rename, a heart on an old Post reaches the renamed Watch and its Post is updated; nothing is re-posted
- [ ] Test: rename onto an existing name is rejected and changes nothing
- [ ] README: `/rename`
- [ ] No deprecated libraries or APIs
