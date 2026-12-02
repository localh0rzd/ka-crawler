# 02: Seen-listing memory and first run

**What to build:** The crawler remembers what it has already handled, so I'm notified about each listing at most once per search, even across restarts. Adding a new search doesn't flood me: the first run silently marks currently online listings as seen (seeding from a few result pages), unless the search sets `backfill: true`, in which case current matches are notified. A listing that didn't match is re-evaluated when its description changes and notified if it now matches. A listing is only recorded as notified after Telegram confirms delivery.

**Blocked by:** 01

**Status:** done

- [x] SQLite store records per (search name, ad ID): description hash, match status, notified flag, timestamps; tracks whether a search has been seeded
- [x] Second cycle over the same fixtures sends nothing
- [x] State survives a restart (new store instance on same file)
- [x] First run without backfill: listings recorded, no Telegram calls; first run with backfill: matches notified
- [x] Unmatched listing whose description changes so it now matches → notified once
- [x] Telegram send failure → listing not marked notified; next cycle retries it
- [x] Only unseen or changed listings are fetched (seen listings on page 1 are not re-opened unless needed for change detection as specified)
