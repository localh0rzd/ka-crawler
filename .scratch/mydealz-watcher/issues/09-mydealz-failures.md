# 09: mydealz block and layout detection

**What to build:** HTTP 403/429 or a real challenge page → blocked, exponential backoff for the mydealz Source only. A page that loads but yields 0 Threads → layout change. Both → admin warning naming the Source, at most once per hour per kind. The reCAPTCHA sitekey present on every normal page must not count as a challenge. Spec stories 9, 28.

**Blocked by:** 04

**Status:** ready-for-agent

- [ ] Fixtures: a layout-broken page (derived), a challenge page if one can be captured, else a derived one documented as such
- [ ] Test: normal `/alles` fixture is not detected as blocked
- [ ] Test: mydealz blocked while Kleinanzeigen keeps polling
- [ ] README: the warnings the admin chat gets for mydealz
- [ ] No deprecated libraries or APIs
