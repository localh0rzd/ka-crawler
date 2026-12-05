# 05: Location picker and radius

**What to build:** Kleinanzeigen [Location / radius]: reply prompt for a city → Kleinanzeigen location suggestions (same lookup as `ka_crawler.location`, exposed so the Admin chat can call it) shown as up to 8 buttons → choosing one shows radius buttons 5…200 (current one marked) → stores `location` (chosen label), `location_id`, `radius_km` together and reseeds. [Radius] alone when a location is set. [Nationwide] removes all three. No suggestion → error + fresh prompt; blocked/failed lookup → the error, nothing saved. Spec decision 11.

**Blocked by:** 02, 03

**Status:** ready-for-agent

- [ ] Tests: city → suggestions → pick → radius saves all three and reseeds; several suggestions offered (not silently the first); nationwide clears all three; no suggestions; blocked lookup; radius-only change
- [ ] README: location picker
- [ ] No deprecated libraries or APIs
