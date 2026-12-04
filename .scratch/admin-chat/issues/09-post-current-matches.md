# 09: "Post current matches" button

**What to build:** The reply to `/add` (without `backfill`) and to `/edit` offers a "Post current matches" button. Pressing it makes the Watch's next cycle post the matches currently online that have no Post yet (Kleinanzeigen: the pages a seeding reads; mydealz: page 1 of `/alles`, plus `/hot` when `min_temperature` is set), through the normal send path. Spec decision 8.

**Blocked by:** 05

**Status:** ready-for-agent

- [ ] Tests: matches without a Post are posted once; already-posted items are not posted again; pressing twice does not double-post
- [ ] README: the button
- [ ] No deprecated libraries or APIs
