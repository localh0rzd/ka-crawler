# 08: Hearted Threads: hourly re-check, expiry, reactivation, deletion

**What to build:** A Hearted Thread is re-checked from its Thread page once per `mydealz.recheck_interval` (default 1 h), spread over cycles (a few per cycle), and its Post edited in place through `tgpost` when title, price, temperature, voucher code, image or description changed. It is never deleted for no longer matching its Watch. Expired → caption prefixed `❌ Abgelaufen`, still re-checked. Reactivated → prefix removed and a reply `✅ Wieder aktiv` sent to the Post. Expired for `mydealz.expired_watch_days` (default 30) → no longer re-checked, prefix stays. Deleted → `❌ Gelöscht`, no longer re-checked. Un-hearting stops the re-check. Spec stories 32–39.

**Blocked by:** 06

**Status:** ready-for-agent

- [ ] Fixtures: expired Thread page, deleted Thread response (capture what the site really answers)
- [ ] Tests for each transition: change → edit, expired, reactivated (reply sent), 30 days expired → stop, deleted → stop, un-hearted → stop
- [ ] Test: a temperature change alone edits the caption
- [ ] Test: no more than the per-cycle limit of re-checks in one cycle
- [ ] README and `config.example.yaml`: hearting mydealz Posts, `recheck_interval`, `expired_watch_days`, the ❌/✅ markers
- [ ] No deprecated libraries or APIs
