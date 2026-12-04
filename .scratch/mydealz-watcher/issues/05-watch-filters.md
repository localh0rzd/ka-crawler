# 05: All Watch filters

**What to build:** The remaining Watch fields: `price {min, max}` (no price → not excluded), `min_temperature`, `groups {include, exclude}` by url name, `merchants {include, exclude}` (case-insensitive name), `types` (default `[deal, voucher]`), `free_only`, `exclude_local`. Every field optional. Startup logs each Watch's rules. Config errors for unknown types, the same value in include and exclude, min > max. Spec stories 15–21.

**Blocked by:** 04

**Status:** ready-for-agent

- [ ] Unit tests per filter, including Threads without price, merchant or group
- [ ] Fixture with a Voucher and a Discussion; Discussions skipped by default
- [ ] README and `config.example.yaml`: every new Watch field with an example
- [ ] No deprecated libraries or APIs
