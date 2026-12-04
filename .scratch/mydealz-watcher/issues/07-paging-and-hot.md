# 07: Paging after downtime and late temperature via `/hot`

**What to build:** When page 1 of `/alles` holds no known Thread, read further pages (at most 5, polite delays) until one does; hitting the limit logs a warning. Read `/hot` page 1 every cycle (follow its redirect; capture the fixture first). Every Thread seen on any page read is stored with its fresh list data and re-evaluated against every Watch it has not been posted for, so a Thread that crosses `min_temperature` later is posted then. Reposted/bumped Threads already posted for a Watch are not posted again. Spec stories 25, 26.

**Blocked by:** 05

**Status:** ready-for-agent

- [ ] Fixtures: `/alles` page 2, `/hot`
- [ ] Test: a Thread at 10° not posted, seen later on `/hot` at 200°, posted once
- [ ] Test: downtime gap pages down and posts oldest first; limit warning
- [ ] README: how downtime is caught up and that Threads getting hot later are still posted
- [ ] No deprecated libraries or APIs
