# 01: Tracer bullet — one search, one match, one Telegram message

**What to build:** The thinnest complete path through the whole system. With a minimal config (one search: name, term, explicit `location_id`, `radius_km`, an `all` match rule, a chat ID) and the bot token from the environment, one poll cycle fetches page 1 of the search results (newest first), opens each listing, parses its full description, evaluates the `all` rule over title + description (case-insensitive), and sends a **text-only** Telegram message (title, price, link, description) for each match. A `--once` flag runs one cycle as a dry run and prints matches instead of sending. This proves the scraping assumptions and the end-to-end pipeline on day one.

Includes project skeleton (Python 3.12, `httpx`, `selectolax`, PyYAML, pytest) and capturing real fixture pages from the live site: search results page, no-results page, listing with photos, listing without photos, commercial-seller listing, listing with "VB"/"Zu verschenken" price, location-suggestion JSON.

**Blocked by:** None (can start immediately)

**Status:** done

- [x] Fixture pages saved from kleinanzeigen.de cover all cases listed above
- [x] Parser seam: search page → listing stubs (ad ID, URL, title, TOP flag) + explicit "no results" flag; listing page → ad ID, title, price amount (or none) + raw price text, seller type, location text, full plain-text description, ordered photo URLs — each tested against fixtures
- [x] `run_cycle` accepts config, HTTP client and clock/sleep as injected dependencies
- [x] Primary-seam test: `run_cycle` with an `httpx.MockTransport` serving fixtures sends exactly one Telegram `sendMessage` per matching listing with title, price, link and description; non-matching listings send nothing
- [x] `--once` prints matches and makes no Telegram calls
- [x] Manual check: `--once` against the live site with a real search returns parsed listings
- [x] Temp files (tests and program) go to the OS temp dir (/tmp, %TEMP%)
