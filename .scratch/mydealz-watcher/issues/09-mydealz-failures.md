# 09: mydealz block and layout detection

**What to build:** HTTP 403/429 or a real challenge page → blocked, exponential backoff for the mydealz Source only. A page that loads but yields 0 Threads → layout change. Both → admin warning naming the Source, at most once per hour per kind. The reCAPTCHA sitekey present on every normal page must not count as a challenge. Spec stories 9, 28.

**Blocked by:** 04

**Status:** done

- [x] Fixtures: a layout-broken page (derived), a challenge page if one can be captured, else a derived one documented as such
- [x] Test: normal `/alles` fixture is not detected as blocked
- [x] Test: mydealz blocked while Kleinanzeigen keeps polling
- [x] README: the warnings the admin chat gets for mydealz
- [x] No deprecated libraries or APIs

## Comments

Review notes (2026-12-04):
- Spec gap: a challenge page served with HTTP 503 (Cloudflare's legacy mode) is a plain FetchError, not a block: no back-off, no warning. `classify`'s `status` parameter and 403/429 branch are dead in production (the client already raises `Blocked`).
- Layout change warns without back-off (story 9 says "blocked or broken Source to back off alone"; ticket/story 28 only ask for the warning). Confirm the reading.
- Markers "access denied" / "attention required" are generic; a broken page containing them would be backed off instead of reported as a layout change.
- Standards: back-off timing isn't Telegram code, yet lives in `tgpost/alerts.py` (ADR 0001: tgpost is Telegram only). `WARNING_INTERVAL` also still in `watcher/orchestrator.py`; unused exports of `BACKOFF_*`/`WARNING_INTERVAL`; `CycleReport.blocked` duplicates `retry_after is not None`; `AdminWarner` built per `warn()` call in ka_crawler.
- Test gap: no test shows mydealz and Kleinanzeigen warnings don't suppress each other (the fake Kleinanzeigen Source never warns).
