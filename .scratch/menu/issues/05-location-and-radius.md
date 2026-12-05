# 05: Location picker and radius

**What to build:** Kleinanzeigen [Location]: reply prompt for a city (with [Nationwide] and [Cancel]) → Kleinanzeigen location suggestions (same lookup as `ka_crawler.location`, exposed so the Admin chat can call it) shown as up to 8 buttons plus [Type again] → choosing one stores `location` (chosen label) and `location_id` at once, keeping the current `radius_km`, reseeds and shows the card. Only if no radius was set yet do radius buttons 5…200 follow before saving. The card's [Radius] (only when a location is set) opens the radius buttons, current one marked. [Nationwide] removes all three. No suggestion → error + fresh prompt; blocked/failed lookup → the error, nothing saved. Spec decision 11.

**Blocked by:** 02, 03

**Status:** ready-for-agent

- [ ] Tests: city → suggestions → pick → radius saves all three and reseeds; several suggestions offered (not silently the first); changing the place keeps the radius without asking; nationwide → place asks for a radius before saving; nationwide clears all three; no suggestions; blocked lookup; radius-only change
- [ ] README: location picker
- [ ] No deprecated libraries or APIs
