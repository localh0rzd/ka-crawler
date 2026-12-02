# 06: Block and layout-change detection with admin warnings

**What to build:** When Kleinanzeigen blocks the crawler (HTTP 403/429, captcha/challenge page) the affected search backs off exponentially instead of hammering the site. When a search page loads but yields zero parsed listings without the explicit "no results" message, it's treated as a layout change (broken parser), not as "nothing new". In both cases I get a warning in the admin Telegram chat, at most once per hour per problem kind. A genuinely empty search result is normal and silent.

**Blocked by:** 01

**Status:** done

- [x] 403, 429 and a captcha fixture each classified as blocked; search enters exponential backoff (verified with fake clock)
- [x] Backoff resets after a successful fetch
- [x] Zero-listings page without no-results marker → layout-change warning; no-results fixture → no warning
- [x] Admin warnings rate-limited to once per hour per problem kind (fake clock)
- [x] A problem in one search does not prevent other searches in the same cycle from running
