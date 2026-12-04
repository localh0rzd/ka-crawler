# Spec: mydealz watcher, shared Telegram posting and one Orchestrator

Status: ready-for-agent

Design agreed with the user on 2026-12-04. Vocabulary: `CONTEXT-MAP.md`, `packages/tgpost/CONTEXT.md`, `packages/md_crawler/CONTEXT.md`. Architecture decision: `docs/adr/0001-monorepo-with-shared-telegram-package.md`. Kleinanzeigen behaviour: `DESIGN.md` (unchanged by this spec).

## Problem Statement

The Kleinanzeigen watcher tells me about matching listings within minutes. I want the same for mydealz.de: new Threads on https://www.mydealz.de/alles appear about once a minute, and the good Deals are hot or sold out before I look. I want the Telegram side (photos, comments mode, hearts, editing posts) to be the same proven code, not a copy, and I want one bot, one config, one process.

## Solution

Restructure the repo into a uv workspace with three libraries and one program:

- `tgpost`: all Telegram code, moved out of `ka_crawler` and generalised from "Kleinanzeigen listing" to **Post** keyed by `(source, watch name, item id)`.
- `ka_crawler`: the Kleinanzeigen **Source**, behaviour unchanged.
- `md_crawler`: the new mydealz **Source**.
- `watcher`: the **Orchestrator**. It reads one config, runs every configured Source in its own thread on its own schedule, owns the single Telegram bot, sends and edits Posts, reads hearts and asks Sources to re-check Hearted items.

The mydealz Source polls `/alles` page 1 every 2 minutes (±20 %), reads the Thread data embedded in the page, matches each new Thread against every Watch and posts matches with the main image, a caption and the full description. Hearted Deals are re-checked hourly and their Posts kept up to date, including expiry and reactivation.

## Facts verified 2026-12-04 (plain `curl`, browser User-Agent)

| What | Where |
|---|---|
| New Threads | `GET /alles` → HTTP 200, 30 Threads, newest first. Each Thread is JSON in a `data-vue3='{"name":"ThreadMainListItemNormalizer","props":{"thread":{...}}}'` attribute (HTML-escaped). Fields: `threadId`, `title`, `titleSlug`, `type` (`Deal`, `Voucher`, `Discussion`), `price`, `nextBestPrice`, `percentage`, `shipping {isFree, price}`, `temperature`, `isHot`, `isExpired`, `isGone`, `deletedAt`, `publishedAt`, `merchant {merchantName}`, `mainGroup {threadGroupName, threadGroupUrlName}`, `mainImage {path, name, ext}`, `voucherCode`, `isLocal`, `selectedLocations.isNational`, `listCardDescription` (teaser only), `shareableLink`. |
| Rate | About 30 Threads in 36 minutes. Older Thread ids also appear (reposted or bumped). |
| Thread page | `GET /deals/<slug>-<id>` (a wrong slug is 301-redirected to the canonical one; `/deals/<id>` without a slug answers 410 even for a live Thread, so never build it). The same address is the Post link; `/share-deal/<id>` (`shareableLink`) redirects through a third-party tracker and is neither fetched nor posted. The page carries `window.__INITIAL_STATE__` with the full Thread data, including the description and the current temperature. |
| Hot page | `GET /hot` answers 301. Follow it and capture a fixture before relying on it. |
| Captcha | Every page contains a reCAPTCHA sitekey (login widget). The word "captcha" alone does not mean blocked. |

To verify during implementation: page 2 URL of `/alles`, the image URL built from `mainImage`, where the description sits in `__INITIAL_STATE__`, what a deleted Thread answers, and how a block looks.

## User Stories

### One program

1. As a user, I want one process (`watcher`) that runs both Sources, so that I run and deploy one thing.
2. As a user, I want one bot for both Sources, so that hearts work for every Post and the 2 s send pacing is global.
3. As a user, I want one YAML config with `telegram:`, an optional `kleinanzeigen:` and an optional `mydealz:` section, so that a Source without a section simply does not run; at least one is required.
4. As a user, I want my old ka config (top-level `searches:`) rejected with an error that shows the new layout, so that I convert it once.
5. As a user, I want my existing ka SQLite file migrated in place into the shared state file, so that no listing is posted twice and existing Posts stay Hearted.
6. As a user, I want the startup Telegram check to run once over the chats of every Source, so that misconfiguration fails before any polling.
7. As a user, I want `--once` to dry-run every Source and `--once --source mydealz` one Source, so that I can tune Watches against live data.
8. As a user, I want a slow Kleinanzeigen cycle never to delay the mydealz poll, so that mydealz stays at 2 minutes.
9. As a user, I want a blocked or broken Source to back off alone, with admin warnings naming the Source (at most hourly per Source and kind), so that the other keeps working.
10. As a user, I want a crashed Source thread logged, reported to the admin chat and restarted after a pause, so that the process never dies because of one Source.
11. As a user, I want the Kleinanzeigen watcher to behave exactly as today, so that the refactor costs me nothing.
12. As a user, I want one systemd unit, one Docker image and one example compose file, so that deployment stays simple.

### mydealz Watches

13. As a user, I want named Watches under `mydealz.watches`, each with its own optional chat, so that different interests go to different chats.
14. As a user, I want the same `match` block as Kleinanzeigen (`all`, `any`, `none`, `regex`; case-insensitive; title plus full description), so that I already know how to write them.
15. As a user, I want `match.price: {min, max}` (same shape as Kleinanzeigen); a Thread without a price is not excluded by it.
16. As a user, I want `min_temperature`, so that I only see Deals the community likes.
17. As a user, I want `groups: {include, exclude}` by group url name (e.g. `food`), validated against names seen on the site where possible, so that I can limit Watches to mydealz's own categories.
18. As a user, I want `merchants: {include, exclude}` by merchant name (case-insensitive), so that I can follow or avoid shops.
19. As a user, I want `types`, default `[deal, voucher]`, so that Discussions are skipped unless I ask for them.
20. As a user, I want `free_only` (price 0 or free voucher) and `exclude_local` (skip Threads with `isLocal` and not national), so that I can filter cheaply.
21. As a user, I want every Watch field optional, so that an empty Watch posts every new Thread of the default types.
22. As a user, I want a Thread that matches several Watches to get one Post per Watch.
23. As a user, I want `backfill: true` per Watch to post current matches on first start; otherwise the first start records what is there silently.

### Polling mydealz

24. As a user, I want `/alles` page 1 polled every `mydealz.interval` (default 2 min, ±20 % jitter).
25. As a user, I want the poll to page further (at most 5 pages, with polite delays) when page 1 contains no Thread already known, so that nothing is missed after downtime; hitting the limit logs a warning.
26. As a user, I want `/hot` page 1 read each cycle too (later narrowed: only while some Watch has `min_temperature`), and every Thread seen on any page read re-evaluated with its fresh list data while it has not been posted for that Watch, so that a Deal that gets hot later still reaches me through `min_temperature`.
27. As a user, I want the Thread page fetched only for Threads that pass every rule that does not need the description, and only once per Thread per cycle, so that requests stay low.
28. As a user, I want a page that loads but yields 0 Threads treated as a layout change, and HTTP 403/429 or a real challenge page treated as a block with exponential backoff.

### The Post

29. As a user, I want the main image with a caption: title, price (with the old price or discount if given), shipping, merchant, temperature, group, voucher code, link.
30. As a user, I want the full description as a follow-up message, or in the comment thread in comments mode, exactly as Kleinanzeigen Posts do.
31. As a user, I want a Thread without an image posted as text only.

### Hearted Threads

32. As a user, I want hearts read every cycle, as today.
33. As a user, I want each Hearted Thread re-checked from its Thread page once per `mydealz.recheck_interval` (default 1 h), spread over cycles (a few per cycle), and its Post edited in place when title, price, temperature, voucher code, image or description changed.
34. As a user, I want a Hearted Thread never deleted for no longer matching its Watch.
35. As a user, I want an Expired Thread's caption prefixed with `❌ Abgelaufen` while it keeps being re-checked.
36. As a user, I want a reactivated Thread to lose the prefix and get a reply `✅ Wieder aktiv` to its Post, so that I am notified.
37. As a user, I want re-checking to stop after a Thread has been Expired for `mydealz.expired_watch_days` (default 30); the Post keeps its prefix.
38. As a user, I want a deleted Thread marked `❌ Gelöscht` and no longer re-checked.
39. As a user, I want un-hearting to stop the re-check, as today.

## Implementation Decisions

- uv workspace: `packages/tgpost`, `packages/ka_crawler`, `packages/md_crawler`, `packages/watcher`. Command `watcher`. Repo rename to `deal-watch` is the user's job.
- `tgpost` owns: the Post value (photos, caption, body text, link), sending with pacing and retries, comments mode, the Message map and heart tables, reaction polling, Post editing (caption, photos, description chunks, extra photos, undeletable-message handling, ❌ markers), the startup check, admin warnings. It knows nothing about any site.
- Post key: `(source, watch name, item id)`. Kleinanzeigen's search name is its watch name. Existing map rows migrate with `source = 'kleinanzeigen'`.
- Each Source owns its items table, its watched flag, its matching and its re-check timing, and calls Telegram only through an interface the Orchestrator provides.
- Concurrency: one thread per Source. All Telegram calls go through the Orchestrator's single owner (worker or lock), which also does the reaction polling. One SQLite connection per thread on the one state file (WAL).
- Kleinanzeigen-specific behaviour that today lives in the notifier (e.g. "no longer matching → delete, stay watched") stays Kleinanzeigen behaviour; mydealz uses "never delete".
- No deprecated libraries or APIs (see the project memory and `pyproject.toml` warning filters).

## Testing Decisions

- Kleinanzeigen tests keep passing; only import paths and fixtures for the new config layout may change.
- `tgpost` tests are the moved notifier/update tests, now against Posts instead of listings.
- mydealz parser tests against saved fixtures: `/alles`, `/alles` page 2, `/hot`, a Deal page, a Voucher page, a Thread without image, an expired Thread, a deleted Thread, a layout-broken page.
- Primary seam for mydealz: one cycle with an `httpx.MockTransport` serving fixtures and a fake Telegram, asserting which Posts are sent or edited.
- Orchestrator tests: two fake Sources, one slow, one failing; the other keeps its schedule.

## Out of Scope

- Hot reload of the config, web UI, Sources other than Kleinanzeigen and mydealz.
- Logging in to mydealz, voting, alerts on the mydealz side.
- Re-checking Threads that are not Hearted, beyond what the pages read anyway (story 26).
