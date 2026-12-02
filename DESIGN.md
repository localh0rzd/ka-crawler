# ka-crawler — Design

Watches Kleinanzeigen (kleinanzeigen.de) searches around a city and sends a Telegram
notification (photos, full description, link) when a listing matches a configured filter.

Status: design agreed 2026-12-02, not yet implemented.

## Stack & runtime

- Python 3.12, `httpx` (HTTP), `selectolax` (HTML parsing), SQLite (state).
- Telegram via plain Bot API calls over `httpx` — no bot framework (we only send).
- Single **long-running process**, deployed as a systemd service with `Restart=always`
  on an always-on home machine (home server / Pi). Alternatively a Docker image with an
  example docker compose file (config bind mount, state volume, token via env file,
  `restart: unless-stopped`). Home IPs are far less likely to be
  blocked than VPS/datacenter IPs.
- Bot token from env var (`TELEGRAM_BOT_TOKEN`), never in the config file.
- Config changes require a restart (no hot reload).
- `--once` flag: run one poll cycle as a dry run, printing matches instead of sending.

## Data acquisition

Plain HTML scraping of the public website. No private mobile API and no headless browser
(Playwright only as a later fallback if we get blocked).

Verified working on 2026-12-02 with plain `curl` + browser User-Agent (HTTP 200, no captcha):

| What | Endpoint / selector |
|---|---|
| Location lookup | `GET /s-ort-empfehlungen.json?query=<city>` → `{"_<id>": "<label>", ...}` (e.g. `_4233: "Leipzig - Sachsen"`) |
| Search results | `GET /s-<city-slug>/<term>/k0l<locationId>r<radiusKm>` → 25 listings/page, `data-adid`, `data-href="/s-anzeige/..."` |
| Listing page | `GET /s-anzeige/<slug>/<adid>-<cat>-<loc>` |
| Description | `#viewad-description-text` (HTML with `<br>`, needs unescape) |
| Price | `#viewad-price` |
| Photos | `https://img.kleinanzeigen.de/api/v1/prod-ads/images/<xx>/<uuid>?rule=$_<n>.AUTO` |

Long-term stability (days of polling) is **not yet proven**; see failure handling below.

## Configuration (YAML)

```yaml
telegram:
  default_chat_id: 123456789
  admin_chat_id: 123456789      # receives error/blocked warnings

searches:
  - name: rennrad-leipzig
    term: rennrad
    location: Leipzig            # resolved once at startup, logged as "Leipzig → 4233 (Leipzig - Sachsen)"
    location_id: 4233            # optional explicit override
    radius_km: 10                # must be one of 5/10/20/30/50/100/150/200
    chat_id: 123456789           # optional, defaults to telegram.default_chat_id
    private_only: false          # optional, skip commercial sellers
    backfill: false              # optional, notify about existing matches on first run
    match:                       # all fields optional; case-insensitive; title + full description
      all: ["unbenutzt"]         # every term must appear
      any: ["OVP", "originalverpackt"]  # at least one must appear
      none: ["defekt", "bastler"]       # reject if any appears
      regex: "\\b(52|54) ?cm\\b"
      price: {min: 50, max: 300}
```

- Location: name resolved at startup to the top suggestion; ambiguity is handled by the
  log line plus the optional `location_id` override.
- Radius is validated against the values Kleinanzeigen accepts.
- TOP (sponsored) and commercial listings are kept by default and run through the normal
  filter; dedup handles repeated TOP ads. `private_only` excludes commercial sellers.

## Poll loop

Per search, every ~5 minutes with ±30% jitter:

1. Fetch search results page 1, sorted newest first.
2. For each listing ID not yet seen (or seen-but-changed, see state), fetch the listing page,
   with 2–5 s randomized delay between requests.
3. Parse title, price, seller type, full description, photo URLs.
4. Evaluate the `match` rule.
5. On match → send Telegram notification, record as notified.

## Telegram notification

Limits: album ≤ 10 photos, caption ≤ 1024 chars, text message ≤ 4096 chars.

1. `sendMediaGroup` with up to 10 photos; caption = title, price, location, link.
   Photos are **downloaded by us and uploaded** (Telegram fetching from
   `img.kleinanzeigen.de` may fail).
2. Follow-up `sendMessage` with the full description (split if > 4096 chars).
3. Listing without photos → just a text message with header + description.

## State (SQLite)

- Table of seen listings: `search_name`, `ad_id`, description hash, matched/notified flag,
  timestamps.
- Notify **once per listing per search**.
- A listing that did not match is re-evaluated if its description hash changes; if it
  now matches, notify.
- **First run of a search** (no state for it): seed seen listings silently, fetching a few
  result pages. Unless `backfill: true`, in which case current matches are notified.

## Failure handling

- HTTP 403/429 or a captcha/challenge page → treat as blocked, exponential backoff.
- Search page loaded but **0 listings parsed and no explicit "no results" message**
  → treat as a layout change (parser broken), not as an empty result.
- Both cases → warning to `admin_chat_id`, rate-limited to at most once per hour.
- Telegram send failure → retry with backoff; do not mark as notified until sent.

## Testing

- Parser tests against saved HTML fixtures (search page, listing page, no-results page,
  listing without photos).
- Unit tests for the match rule.
- `--once` dry-run for tuning filters against live data.
