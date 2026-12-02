# Spec: Kleinanzeigen watcher with Telegram notifications

Status: ready-for-agent

Design reference: `DESIGN.md` at the repo root (agreed 2026-12-02).

## Problem Statement

I'm looking for specific items on Kleinanzeigen near where I live. The site's own saved-search
alerts only match on the title/search term and arrive late, so I keep checking manually and
reading full descriptions to find the listings that actually fit (e.g. "unbenutzt", right size,
not "defekt", within a price range). Good offers are gone before I see them.

## Solution

A long-running process on my home server that, for each search I configure (search term,
location + radius, match rule), polls Kleinanzeigen every few minutes, opens every new listing,
checks the full description against my match rule, and sends me a Telegram message with the
listing's photos, full description and a link the moment something matches. It never notifies
me twice about the same listing, stays quiet about what was already online when I add a search,
and warns me on Telegram if it gets blocked or the site's layout changes.

## User Stories

### Configuring searches

1. As a user, I want to define multiple searches in one YAML config file, so that I can watch several items at once.
2. As a user, I want each search to have a search term, so that the crawler queries Kleinanzeigen for what I'm looking for.
3. As a user, I want to specify a location by city name, so that I don't have to look up internal IDs.
4. As a user, I want to specify a radius in kilometers per search, so that I only get listings within a reachable distance.
5. As a user, I want an invalid radius (not one of 5/10/20/30/50/100/150/200) rejected at startup with a clear message, so that I don't silently get wrong results.
6. As a user, I want the resolved location logged at startup (e.g. "Leipzig → 4233 (Leipzig - Sachsen)"), so that I can verify the right place was picked.
7. As a user, I want to optionally override the location with an explicit location ID, so that I can fix ambiguous city names.
8. As a user, I want a city name that resolves to nothing to fail startup with a clear error, so that I notice typos.
9. As a user, I want to give each search a name, so that logs, state and warnings identify which search they concern.
10. As a user, I want to define a default Telegram chat in the config, so that I don't repeat it for each search.
11. As a user, I want to optionally route a search to a different Telegram chat, so that I can share some alerts with others (e.g. a group).
12. As a user, I want to configure an admin chat for warnings, so that operational problems reach me separately from listing alerts.
13. As a user, I want the bot token read from an environment variable, so that the secret is not stored in the config file.
14. As a user, I want startup to fail clearly when the bot token or required config fields are missing, so that misconfiguration is caught immediately.

### Match rule

15. As a user, I want to list terms that must all appear, so that I only get listings mentioning every essential property.
16. As a user, I want to list terms of which at least one must appear, so that I can cover synonyms (e.g. "OVP" / "originalverpackt").
17. As a user, I want to list terms that exclude a listing, so that I never see "defekt" or "Bastler" offers.
18. As a user, I want to give an optional regular expression, so that I can express patterns like sizes ("52 cm" / "54cm").
19. As a user, I want an optional min/max price, so that I only see listings in my budget.
20. As a user, I want matching to be case-insensitive, so that capitalisation in listings doesn't matter.
21. As a user, I want matching to run over the title and the full description, so that details only mentioned in the description are found.
22. As a user, I want every part of the match rule to be optional, so that a search with no rule notifies me about every new listing.
23. As a user, I want listings without a parsable price (e.g. "VB" only, "Zu verschenken") handled predictably by the price filter, so that I know whether they'll reach me. (Decision: no numeric price → price filter does not exclude it.)
24. As a user, I want an optional "private sellers only" switch per search, so that I can skip commercial dealers.
25. As a user, I want sponsored ("TOP") listings to be treated like any other listing, so that I don't miss a relevant one, without being notified repeatedly.

### Polling

26. As a user, I want each search polled about every 5 minutes, so that I hear about new listings quickly.
27. As a user, I want polling intervals randomised (±30%), so that the traffic doesn't look like a bot.
28. As a user, I want a 2–5 s random pause between requests, so that the crawler stays polite and avoids blocks.
29. As a user, I want results fetched sorted newest-first and only page 1 on regular polls, so that request volume stays low.
30. As a user, I want only unseen listings opened, so that the crawler doesn't refetch what it already evaluated.
31. As a user, I want the process to keep running indefinitely and survive transient errors in one search without stopping the others, so that it's reliable unattended.

### Notifications

32. As a user, I want a matching listing sent as an album of up to 10 photos, so that I can judge the item visually in Telegram.
33. As a user, I want the album caption to contain title, price, location and a link, so that I can open the listing in one tap.
34. As a user, I want the full description sent as a follow-up message, so that I can read everything without opening the site.
35. As a user, I want descriptions longer than Telegram's message limit split into multiple messages, so that nothing is cut off.
36. As a user, I want captions trimmed to Telegram's caption limit, so that sending never fails because of length.
37. As a user, I want a listing without photos sent as a text-only message, so that it still reaches me.
38. As a user, I want photos downloaded by the crawler and uploaded to Telegram, so that delivery doesn't depend on Telegram fetching from Kleinanzeigen's image servers.
39. As a user, I want a listing only marked as notified after Telegram confirmed delivery, so that a failed send is retried rather than lost.

### Deduplication and state

40. As a user, I want to be notified about a given listing at most once per search, so that my chat isn't spammed.
41. As a user, I want a listing that didn't match to be re-evaluated if its description changes and notified if it now matches, so that edits that add the key info aren't missed.
42. As a user, I want state to survive restarts, so that a restart doesn't resend old listings.
43. As a user, I want a newly added search to silently mark currently online listings as seen (fetching a few result pages), so that I'm not flooded on the first run.
44. As a user, I want an optional backfill switch per search, so that I can choose to be notified about matches already online.

### Failures and operations

45. As a user, I want blocks (HTTP 403/429, captcha/challenge page) detected and answered with exponential backoff, so that the crawler recovers instead of hammering the site.
46. As a user, I want a search page that loaded but yielded zero parsed listings without an explicit "no results" message treated as a layout change, so that a broken parser doesn't look like "nothing new".
47. As a user, I want blocks and layout changes reported to my admin Telegram chat at most once per hour, so that I know about problems without alert spam.
48. As a user, I want a genuinely empty search result to be treated as normal, so that rare items don't cause false alarms.
49. As a user, I want readable logs of each cycle (search, listings seen, matches, errors), so that I can debug via the service journal.
50. As a user, I want a `--once` dry-run mode that runs a single cycle and prints matches instead of sending them, so that I can tune match rules against live data.
51. As a user, I want to run it as a systemd service with automatic restart, so that it survives crashes and reboots.
51a. As a user, I want a Docker image and an example docker compose file (config mount, state volume, token via env file, auto-restart), so that I can run it as a container instead.
52. As a user, I want config changes to take effect after a restart, so that behaviour is predictable.
53. As a developer, I want tests and the program to put temporary files in the OS temp directory (/tmp on Linux, %TEMP% on Windows), so that nothing litters the repo.

## Implementation Decisions

- **Language/stack**: Python 3.12; `httpx` for all HTTP (Kleinanzeigen and Telegram Bot API); `selectolax` for HTML parsing; SQLite (stdlib) for state; YAML config. No Telegram bot framework.
- **Process model**: single long-running process with an internal scheduler; each search has its own next-due time. Deployed as a systemd service (`Restart=always`) or via Docker / docker compose (`restart: unless-stopped`) on a home machine.
- **Modules**
  - *Config*: loads and validates YAML into typed search definitions; validates radius values, required fields, regex compilability; reads bot token from env.
  - *Location resolver*: resolves a city name via Kleinanzeigen's location-suggestion JSON endpoint to `(id, label)`; explicit `location_id` bypasses it. Resolved once at startup.
  - *Kleinanzeigen client*: builds search URLs (term, location ID, radius, newest-first sort, page), fetches search and listing pages with browser-like User-Agent and randomized inter-request delay; classifies responses (ok / blocked / not found).
  - *Parser*: pure functions. Search page → list of listing stubs (ad ID, URL, title, is-TOP) plus an explicit "no results" flag. Listing page → full listing (ad ID, title, price amount or none + raw price text, seller type private/commercial, location text, full description as plain text, ordered photo URLs).
  - *Matcher*: pure function `(match rule, listing) → bool` implementing all/any/none/regex/price, case-insensitive over title + description.
  - *Store*: SQLite-backed record per `(search name, ad ID)` holding description hash, match status, notified flag, timestamps; also tracks whether a search has been seeded.
  - *Notifier*: Telegram Bot API client; `sendMediaGroup` (≤10 photos, uploaded as files after download, caption ≤1024 chars on first item), `sendMessage` for description chunks (≤4096 chars) and admin warnings; honours Telegram 429 `retry_after`.
  - *Cycle orchestrator*: `run_cycle` — for each due search: fetch search page → detect block/layout change → for unseen or changed listings fetch + parse → match → notify → persist. Handles first-run seeding (several pages, no notification unless backfill).
  - *Health/alerting*: exponential backoff per search on block; admin warnings rate-limited to once per hour per problem kind.
  - *CLI entry point*: runs forever by default; `--once` runs one cycle in dry-run mode, printing matches.
- **Kleinanzeigen endpoints (verified 2026-12-02)**: location suggestions JSON keyed `_<id>` → label; search path `/s-<slug>/<term>/k0l<id>r<radius>`; listing description in `#viewad-description-text`; price in `#viewad-price`; images on `img.kleinanzeigen.de` with a `rule` query parameter selecting size.
- **Dedup semantics**: notify once per (search, ad). Non-matching listings store a description hash; a changed hash triggers re-evaluation. Re-fetching seen-but-unmatched listings happens only when they reappear on page 1 (no separate rescan of old listings).
- **Price parsing**: numeric amount extracted from price text; "VB" marks negotiable; missing/non-numeric amount does not fail the price filter.
- **Dependencies injected into `run_cycle`**: config, store, HTTP client (one `httpx.Client` used for both Kleinanzeigen and Telegram), clock/sleep function — enabling the test seam below.
- **Temporary files**: any temp files (e.g. downloaded photos before upload) go to the OS temp dir via the standard library, never the repo.

## Testing Decisions

- **Good tests** assert externally visible behaviour — what Telegram calls would be made with what content, what gets persisted, what warnings are sent — not internal function calls or data structures.
- **Primary seam: one poll cycle at the network boundary.** Tests call `run_cycle` with an `httpx.Client` backed by `httpx.MockTransport`, which serves saved real Kleinanzeigen HTML/JSON fixtures and records all Telegram Bot API requests; a temporary SQLite file; and a fake clock/sleep so jitter, backoff and rate limits run instantly. Covers: match → album + description messages; no match → nothing sent; dedup across cycles; re-evaluation on edited description; first-run seeding vs backfill; `private_only`; block detection + backoff + rate-limited admin warning; layout-change detection vs genuine empty result; Telegram failure → not marked notified, retried next cycle; long description splitting; listing without photos.
- **Match rule** is tested through the primary seam using fixture listings and varying config rules — no separate matcher unit tests.
- **Secondary seam: parser in isolation** (fixture HTML → parsed listing / search results), so that when Kleinanzeigen's markup changes, a failing test names the broken field.
- **Fixtures**: real pages saved from the site — a search results page, a no-results page, a listing with photos, a listing without photos, a commercial-seller listing, a listing with "VB"/"Zu verschenken" price, a captcha/blocked response, and the location-suggestion JSON.
- **Temp files** in tests use pytest's `tmp_path` (OS temp dir: /tmp on Linux, %TEMP% on Windows).
- **Prior art**: none — greenfield repo. Test runner: pytest.

## Out of Scope

- Kleinanzeigen's private mobile-app API and headless browser scraping (Playwright is a later fallback only if blocks occur).
- LLM / semantic matching of descriptions.
- Interactive Telegram bot commands (adding/editing searches via chat); the bot only sends.
- Hot reload of the config.
- Structured attributes beyond term + location + radius + category white-/blacklist (+ price filter applied locally).
- Proxies / IP rotation.
- Multi-user support or a web UI.

## Further Notes

- Long-term scraping stability is unproven: only a handful of requests were tested. Block detection and admin warnings exist to surface this early; consider an early ticket that captures fixtures and validates the parser against live pages.
- Respect the site: low request rate, single page per poll, no parallel fetching.
- Implementation runs with Sonnet (medium effort), review with Opus (medium effort), per `CLAUDE.md`.
