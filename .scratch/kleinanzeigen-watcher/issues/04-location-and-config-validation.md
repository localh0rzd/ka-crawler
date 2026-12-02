# 04: Location by city name and config validation

**What to build:** I write `location: Leipzig` and `radius_km: 10` instead of looking up IDs. At startup each city name is resolved via Kleinanzeigen's location-suggestion endpoint (top suggestion) and logged, e.g. "Leipzig → 4233 (Leipzig - Sachsen)"; an explicit `location_id` overrides resolution. Misconfiguration fails startup with a clear message. Telegram routing: a global default chat, an optional per-search chat, and an admin chat.

**Blocked by:** 01

**Status:** done

- [x] City name resolves via the location JSON fixture; resolution is logged with ID and label
- [x] `location_id` bypasses the lookup
- [x] Unknown city → startup error naming the search and city
- [x] Radius not in 5/10/20/30/50/100/150/200 → startup error
- [x] Invalid regex, missing required fields, missing `TELEGRAM_BOT_TOKEN` → clear startup errors
- [x] Per-search `chat_id` overrides `default_chat_id`; `admin_chat_id` parsed for later use
- [x] Each search has a `name` used in logs and state
