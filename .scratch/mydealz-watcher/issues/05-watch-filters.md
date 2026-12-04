# 05: All Watch filters

**What to build:** The remaining Watch fields: `match.price {min, max}` (no price → not excluded), `min_temperature`, `groups {include, exclude}` by url name, `merchants {include, exclude}` (case-insensitive name), `types` (default `[deal, voucher]`), `free_only`, `exclude_local`. Every field optional. Startup logs each Watch's rules. Config errors for unknown types, the same value in include and exclude, min > max. Spec stories 15–21.

**Blocked by:** 04

**Status:** done

- [x] Unit tests per filter, including Threads without price, merchant or group
- [x] Fixture with a Voucher and a Discussion; Discussions skipped by default
- [x] README and `config.example.yaml`: every new Watch field with an example
- [x] No deprecated libraries or APIs

## Comments

Review notes (2026-12-04), all addressed in a follow-up:
- Story 17 group-name validation done: after each cycle, once at least 200 Threads are stored (`GROUP_CHECK_MIN_THREADS`), a configured group name no stored Thread had is warned about once per (Watch, name) per run. Tested at the cycle seam; documented in the README.
- `free_only` keeps the 100 % voucher assumption (documented in the README as an assumption, not yet seen in real data) but now applies by Thread type: a Discussion is never free (test with live Discussion 2506012, price 0).
- Shared helpers moved to `watchconfig` and used by both Sources: `number`, `flag`, `PriceRange` (+ `parse_price_range`, `contains`), `IncludeExclude` (+ `parse_names`), `parse_include_exclude`, `MatchRule.describe()`. ka_crawler's `_parse_categories` shares only the parsing shape (`parse_include_exclude`: keys, parser per list, overlap error); `Categories` stays in ka_crawler because its values are ids with resolve-at-startup allowed/denied semantics. ka messages unchanged.
- Thread types are a `ThreadType` enum (`Thread.kind`) used by config, matcher and `_is_free`; `Watch` is built with keyword arguments; `IncludeExclude` precomputes casefolded sets; the stale "only Kleinanzeigen has price" comment is fixed; startup log labels read `groups include=... exclude=...`.
