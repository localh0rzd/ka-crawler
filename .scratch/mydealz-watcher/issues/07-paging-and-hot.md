# 07: Paging after downtime and late temperature via `/hot`

**What to build:** When page 1 of `/alles` holds no known Thread, read further pages (at most 5, polite delays) until one does; hitting the limit logs a warning. Read `/hot` page 1 every cycle (follow its redirect; capture the fixture first). Every Thread seen on any page read is stored with its fresh list data and re-evaluated against every Watch it has not been posted for, so a Thread that crosses `min_temperature` later is posted then. Reposted/bumped Threads already posted for a Watch are not posted again. Spec stories 25, 26.

**Blocked by:** 05

**Status:** done

- [x] Fixtures: `/alles` page 2, `/hot`
- [x] Test: a Thread at 10° not posted, seen later on `/hot` at 200°, posted once
- [x] Test: downtime gap pages down and posts oldest first; limit warning
- [x] README: how downtime is caught up and that Threads getting hot later are still posted
- [x] No deprecated libraries or APIs

## Comments

- Fixtures captured live 2026-12-04 with one plain request each (browser User-Agent): `alles_page2.html` (`/alles?page=2`, the page 2 URL) and `hot.html` (`/hot` answers 301 to `/trending`, followed). Untrimmed like the other list fixtures; 30 Threads each, page 2 disjoint from the `alles.html` fixture. Covered by parser tests.
- Store semantics changed: a Watch's decision is final (`handled`) only when the Thread was posted, seeded silently while passing the list rules, or failed the `match` rule (description is not re-read). A Thread failing a list-page rule (price, temperature, ...) is re-evaluated each time it is seen, cheaply, with no Thread page request. `matched` now means "passed the list rules"; existing rows with `matched = 0` from old `match` failures get one more evaluation.
- Paging only starts when the store already knows some Thread (a fresh install would otherwise read 5 pages and always warn).
- A block on an extra page or `/hot` backs off like a page 1 block; Threads already read are still stored and checked but no Thread page is fetched. A failure on an extra page stops paging; a non-block failure on `/hot` is only reported (no admin warning).
- `/hot` and extra pages are preceded by the same 2-5 s pause as Thread pages. Order: oldest first across the `/alles` pages read, then Threads seen only on `/hot`. A Thread on several pages is evaluated once, with the `/alles` copy.
- Existing tests adapted: cycle tests now see a `/hot` request and one more polite sleep; the watcher jitter test measures from the clock after the poll; fixtures with one new Thread keep a known Thread on page 1 so no paging starts. `FakeMydealz` gained `older_pages`, `hot_threads` (default: same as `threads`), `hot_status`, `older_status`, `list_requests`.
- Review fixes: a Thread that the store has never seen and that only `/hot` shows is recorded silently for every Watch (an unseeded `backfill` Watch excepted), so a store seeded before this ticket does not flood the chat with up to 30 old hot Deals on its first `/hot` read. Story 26 holds: a Thread stored from `/alles` (failing `min_temperature`) and later hot on `/hot` is posted. Story 23 holds: `backfill` still posts the current Threads on a Watch's first run. A new Thread normally appears on `/alles` first (polled every 2 min; hot takes hours), so only downtime beyond the paging limit can make a genuinely new Thread look `/hot`-only. Blocks on `/hot` and later `/alles` pages now escalate the back-off like page 1 (the failure count is restored before counting). Expired Threads (list `isExpired`) never pass the list rules, so a cold Thread that expired is not posted when it crosses `min_temperature`.
- Later change: `/hot` page 1 is requested only when at least one Watch sets `min_temperature`; without one the request and its polite pause are skipped.
