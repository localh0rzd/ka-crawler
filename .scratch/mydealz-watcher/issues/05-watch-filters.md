# 05: All Watch filters

**What to build:** The remaining Watch fields: `price {min, max}` (no price → not excluded), `min_temperature`, `groups {include, exclude}` by url name, `merchants {include, exclude}` (case-insensitive name), `types` (default `[deal, voucher]`), `free_only`, `exclude_local`. Every field optional. Startup logs each Watch's rules. Config errors for unknown types, the same value in include and exclude, min > max. Spec stories 15–21.

**Blocked by:** 04

**Status:** done

- [x] Unit tests per filter, including Threads without price, merchant or group
- [x] Fixture with a Voucher and a Discussion; Discussions skipped by default
- [x] README and `config.example.yaml`: every new Watch field with an example
- [x] No deprecated libraries or APIs

## Comments

Review notes (2026-12-04):
- Story 17's "validated against names seen on the site where possible" is not done: a misspelled group name is accepted silently. Deferred; not covered by any later ticket.
- `free_only` treats a priceless Voucher as free when `percentage >= 100`. The spec doesn't define "free voucher"; this is an assumption not yet seen in real data.
- Standards: `_number`, `_flag`, the price range and include/exclude parsing duplicate ka_crawler helpers instead of living in `watchconfig` (ADR 0001).
