# 07: [Change chat] per Watch, chat titles, `@username` in Watch YAML

**What to build:** A shown Watch gets a [Change chat] button that lists usable Known chats by title plus "default"; choosing one saves the Watch's `chat_id` (or removes it for "default") with edit semantics (applies at the next cycle, no re-seed). `/list` and the shown Watch display chat titles instead of ids (falling back to the id for an unknown chat). `/add`, `/edit` and `/import` accept `chat_id: "@username"`, resolve it to the numeric id on save (the stored and exported YAML stays numeric), and run the chat check as in admin-chat ticket 05. Spec decision 14.

**Blocked by:** 06

**Status:** ready-for-agent

- [ ] Tests: change chat moves future Posts, no re-seed, no re-post; "default" clears `chat_id`; only usable chats listed; `@username` resolved and stored numeric; unknown username rejected and nothing saved
- [ ] README: [Change chat], `@username`
- [ ] No deprecated libraries or APIs
