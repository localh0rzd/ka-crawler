# 08: Hearted Threads: hourly re-check, expiry, reactivation, deletion

**What to build:** A Hearted Thread is re-checked from its Thread page once per `mydealz.recheck_interval` (default 1 h), spread over cycles (a few per cycle), and its Post edited in place through `tgpost` when title, price, temperature, voucher code, image or description changed. It is never deleted for no longer matching its Watch. Expired → caption prefixed `❌ Abgelaufen`, still re-checked. Reactivated → prefix removed and a reply `✅ Wieder aktiv` sent to the Post. Expired for `mydealz.expired_watch_days` (default 30) → no longer re-checked, prefix stays. Deleted → `❌ Gelöscht`, no longer re-checked. Un-hearting stops the re-check. Spec stories 32–39.

**Blocked by:** 06

**Status:** done

- [x] Fixtures: expired Thread page, deleted Thread response (capture what the site really answers)
- [x] Tests for each transition: change → edit, expired, reactivated (reply sent), 30 days expired → stop, deleted → stop, un-hearted → stop
- [x] Test: a temperature change alone edits the caption
- [x] Test: no more than the per-cycle limit of re-checks in one cycle
- [x] README and `config.example.yaml`: hearting mydealz Posts, `recheck_interval`, `expired_watch_days`, the ❌/✅ markers
- [x] No deprecated libraries or APIs

## Comments

- Fixtures captured live (2026-12-04, single polite requests): `thread_expired.html` (Thread 1500000, `isExpired` true) and `thread_deleted.html`. A deleted Thread answers HTTP 410 with a page without `threadDetail`; only 410 counts as deleted (404 and other statuses are ordinary errors that are retried).
- Schedule is wall-clock (epoch) in table `md_hearted` (last check, expired since, stopped), so it survives restarts. A first check is due right after hearting. `resync_hearts()` at `open` picks up hearts given while down. The 30-day and un-heart stops are applied before fetching.
- The per-cycle limit `RECHECK_LIMIT = 3` is a constant, not configurable. A Thread that fails to load (not a block) is marked checked so it cannot starve the others; a block stops the pass and backs off.
- tgpost additions: `Post.marker` (caption/header prefix, kept within the caption limit), `PostSender.reply_to_post`, and `mark_gone(..., replaces=)` so expired -> deleted swaps the marker instead of doubling it.
- Reactivation clears the expired state only after the reply was sent, so a failed reply is retried. A Thread whose Watch left the config is no longer re-checked.
- Review fixes: a Thread page has no `mainGroup`; its main group is the `groups` entry with `isDefault` (falling back to the group stored from the list page), so the first re-check no longer drops the `Gruppe:` line. The test fake `thread_page()` now has the live shape. Re-check blocks escalate the back-off through their own counter (`MdState.recheck_failures`), since the clean poll of each cycle resets the list counter; the session skips the re-check pass after a blocked poll. A hearted backlog that waits more than one `recheck_interval` beyond its due time logs a warning (at most hourly).
