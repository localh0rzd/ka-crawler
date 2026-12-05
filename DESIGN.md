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
- `config.yaml` is optional (ADR 0003): without it the process starts from the token and the state file. The Admin chat and default chat (`telegram.admin_chat_id` / `default_chat_id`) live in the state file (`chat_settings` table), imported once from the file when the database has none; later starts ignore the file's keys with a warning. While there is no Admin chat the start logs a Setup code (`watcher.setupcode`, memory only, 1 hour, single-use, valid in any chat). Any message from a chat that is not the Admin chat (not a channel) also logs a code bound to that chat (`SetupCodes.issue_for`: one per chat per hour, 10 per hour overall, beyond that a debug log only) and gets one neutral reply; the same holds while an Admin chat exists. A group asks only with a bot command (a text starting with `/`); other group messages are ignored (debug log, no reply, no budget). `/claim <code>` from a private chat or group stores it as the Admin chat (moving it when one exists: the old chat gets a best-effort notice, the move stands regardless) and `SourceControl.chats_changed()` applies it live (warnings, and a reload of running Sources, whose builder reads the chats from the database). A Watch without `chat_id` posts to the default chat, or to the Admin chat when none is set. Watches and Source settings live in the SQLite state file (ADR 0002; imported once from the YAML Source sections), not in the file, and apply live: the Orchestrator (`changed(source, *changes)`) starts a Source that should now run (Telegram check + `prepare` in its own thread), stops one that should not, and hands a running Source's session the new section plus one-shot `Change`s (`Reseed`, `Forget`, ...) between two cycles (`SourceSession.apply_changes`). A cycle that is running when a change arrives is cut short at its next checkpoint (`SourceContext.should_stop` is true while a change waits, `stop_reason` says "settings changed" rather than "shutting down"): between searches, result pages and items, never mid-send. What it did not finish stays pending: a first run (backfill) is not marked seeded, the cut search is not marked polled, a "Post current matches" pass stays pending, and the next cycle continues under the new settings without posting again what was posted. A `Reseed` of a Watch whose first run is unfinished keeps its backfill (no quiet marker) and the items it already posted.
- `--once` flag: run one poll cycle as a dry run, printing matches instead of sending (no token
  needed; if one is set, the startup validation below runs first).
- **Startup validation** (`telegram_check.py`; with `--once` only if `TELEGRAM_BOT_TOKEN` is
  set, else a warning): right after the config is loaded, before any Kleinanzeigen request or
  opening the state file, `getMe`, `getWebhookInfo` and, per distinct chat (default, search and
  admin chats, read from the database; the file only seeds it once), `getChat` plus a rights check (`sendChatAction` for private chats,
  `getChatMember` for channels and groups; for a channel target also its discussion group) must
  pass, else exit 2. Token, reachability and webhook problems abort at once; chat problems are
  collected and reported together. Nothing is sent.

## Data acquisition

Plain HTML scraping of the public website. No private mobile API and no headless browser
(Playwright only as a later fallback if we get blocked).

Verified working on 2026-12-02 with plain `curl` + browser User-Agent (HTTP 200, no captcha):

| What | Endpoint / selector |
|---|---|
| Location lookup | `GET /s-ort-empfehlungen.json?query=<city>` → `{"_<id>": "<label>", ...}` (e.g. `_4233: "Leipzig - Sachsen"`) |
| Search results | `GET /s-<city-slug>/<term>/k0l<locationId>r<radiusKm>` → 25 listings/page, `data-adid`, `data-href="/s-anzeige/..."`. Page n: `/s-<city-slug>/seite:n/<term>/...`. Without a city name: `/s-<term>/k0l<id>r<radius>` (page 2: `/s-seite:2/<term>/...`); nationwide: `/s-<term>/k0` (page 2: `/s-seite:2/<term>/k0`). A made-up slug such as `/s-anzeigen/...` gives HTTP 400. |
| Category tree | `GET /s-kategorie-baum.html` → fragment with the full two-level tree: `<li><a data-val="210">Auto, Rad & Boot</a><ul><li><a data-val="216">Autos</a></li>...` (164 ids) |
| Category filter | `k0` becomes `k0c<id>`, location after it: `/s-leipzig/halterung/k0c210l4233r50`, page 2 `/s-leipzig/seite:2/halterung/k0c210l4233r50`, nationwide `/s-seite:2/halterung/k0c161`. A parent id returns all its subcategories; only one id fits; an unknown id silently redirects to the unfiltered search, so ids are validated against the tree. Every listing URL ends `/<adid>-<categoryid>-<locationid>` with the leaf category id. |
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
    # location, location_id and radius_km all omitted: search all of Germany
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
    categories:                  # optional; ids from the category tree
      include: [210]             # a lone integer is accepted; parents cover their subcategories
      exclude: [280]
```

- Location: name resolved at startup to the top suggestion; ambiguity is handled by the
  log line plus the optional `location_id` override.
- Radius is validated against the values Kleinanzeigen accepts. It is required with a location
  or `location_id` and rejected without one, so a forgotten location cannot silently turn a
  search nationwide. An empty `location` string is an error; `null`/absent counts as absent.
  Nationwide searches do no location lookup.
- Categories: the most specific configured id wins (include 210 + exclude 280 = 210 without
  280; exclude 195 + include 197 = everything but 195, plus 197: an include below an excluded
  parent is an exception, not a whitelist; any other include makes a whitelist). The same id in
  both lists is a config error. At startup (normal and `--once`, after the location lookup, only
  if some search uses categories) the tree is fetched once; unknown ids, an unreadable tree,
  a block or a fetch failure, and an empty result (judged by leaf categories) are config errors.
  The ids are expanded to an `allowed` set (whitelist) or a `denied` set. One include id that is
  not an exception goes into the URL as `k0c<id>`; everything else is filtered locally, and
  local filtering always applies. A URL without a parseable category id passes. Without a
  whitelist an id missing from the tree passes. Per search, startup logs the include and exclude
  lists and one line naming the mode (whitelist, or blacklist with or without included exceptions).
- TOP (sponsored) and commercial listings are kept by default and run through the normal
  filter; dedup handles repeated TOP ads. `private_only` excludes commercial sellers.

## Poll loop

Per search, every ~5 minutes (`interval`) with ±30% jitter:

1. Fetch search results page 1, sorted newest first. In a live poll of an already seeded
   search, keep reading pages (at most `max_pages`, 5 by default, with the usual delays) until a page's last non-TOP
   listing is already stored for the search; a page without listings, one adding no new ad id,
   or a stop request also ends it, and hitting the limit logs a warning. All pages are read
   before any listing is handled; with several pages the listings are handled oldest first, so
   an interrupted poll leaves the newest ones unknown and the next poll pages down to the gap
   again. A failing page 2+ is logged and the pages read so far are handled; a block aborts the
   poll. Seeding reads `seed_pages` (3) pages, the dry run only page 1.
   A listing whose URL category is not allowed (and that is not notified or partly sent) is
   not opened: it is saved as a known non-match with a teaser hash that names the category, so
   paging stops at it, later polls skip it without a request, and it is opened again as soon
   as its URL shows an allowed category. A hearted (watched) listing is refreshed as usual
   but `_refresh` calls `matches(..., check_category=False)`, so a category or config change never
   deletes it; the other rules still apply.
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

## Keeping posts up to date

- **Message map.** Every message sent for a listing is stored in the `messages` table:
  `(chat_id, message_id)` -> `(search_name, ad_id)` with a role (`album` slot i, `header`,
  `desc` chunk i, `extra` photo i), the photo URL and the exact text sent. Rows are written in
  the same transaction as the send progress, so a crash mid-send keeps the ids of what was
  already sent. This covers plain chats, channels without a discussion group and channels with
  comments (description chunks are stored under the discussion group's chat id). Listings posted
  before this feature have no map and are not tracked.
- **Heart to watch.** A listing is *watched* while one of its messages carries a heart reaction
  (`❤`/`❤️`). Reactions come from `getUpdates`: `message_reaction_count` in channels
  (anonymous), `message_reaction` in groups and private chats. The bot must be an **admin** to
  receive them, and no webhook may be set. Every `getUpdates` call (the drain at the start of a
  cycle with timeout 0, and the forward wait) sends the same full `allowed_updates` list
  (`message`, `message_reaction`, `message_reaction_count`, `callback_query`, `my_chat_member`), because Telegram remembers the last
  one. Un-hearting the last hearted message unwatches the listing. The flag belongs to the
  listing and survives a delete for no longer matching. Dry run polls no reactions.
  A dedicated `admin-listener` thread (not the Source cycle) long-polls `getUpdates` (2 s, under the
  hub lock) and also asks for `callback_query`; hearts/forwards are queued per Source, other
  `message`/`callback_query` updates go to the Admin chat dispatcher (`watcher.adminchat`,
  `watcher.commands`). Updates from other chats are ignored.
  Hearts are tracked **per user** in groups and private chats (table `heart_users`: chat,
  message, user id or anonymous `actor_chat` id; created in place in existing databases): a
  message is hearted while at least one user's heart is recorded, so one user removing theirs
  does not unwatch what another still hearts. Channels only report totals
  (`message_reaction_count`; a heart count above 0 means hearted). The start-of-cycle drain
  repeats `getUpdates` (timeout 0) until a call returns nothing, and an update is confirmed
  (offset advanced) only after it was recorded; an unparseable update is skipped and confirmed.
- **Recheck.** After the results page, every watched listing of the search that was not
  fetched already is fetched from its stored URL. Non-watched listings are never re-fetched.
- **What gets updated.** Title/price/location: `editMessageCaption` on album slot 0 (or
  `editMessageText` on the header). Description: re-split; changed chunks are edited, new ones
  sent in the same place, surplus ones deleted. Photos: a changed slot is replaced with
  `editMessageMedia` (slot 0 re-sends the caption); photos beyond the album slots are sent after
  the description as extra photos (thread in comments mode, else replies in the chat), tracked
  and edited/deleted later. When the description later needs more chunks than are mapped and
  extra photos exist, the extras are deleted first, the new chunks sent, and the extras sent
  again after them (map order: description chunks, then extras); this cycle's photo diff is
  applied to that re-sent set, so no photo is sent twice. A description growing without extras
  leaves the photos alone; fewer photos delete surplus slots (never slot 0; if no photos are
  left slot 0 keeps its photo). When extras exist and new photos arrive, the last extra group
  (`start = len(old) // 10 * 10`, tail = `old[start:]`; empty tail: just send the new ones) is
  merged: all photos of `want[start:]` are downloaded first (a failure deletes and sends nothing,
  retried next cycle), the destination is resolved, the tail is deleted from the last message
  backwards, then `want[survivors:]` goes out as one album. Changed slots that are resent are
  not edited first. A send failure leaves the map without the deleted ones, so the next cycle
  sends them all in one album. Full groups of 10 are only edited in place; without new photos
  nothing is merged. "message is not modified" counts as success; state is updated
  only for confirmed requests, so failures are retried next cycle.
- **Gone.** A 404/410, or a redirect away from `/s-anzeige/` (deleted ads answer 301 to a
  category page; the final page is checked for a captcha/challenge first, which means
  blocked, not gone), prefixes the caption/header with `❌ Nicht mehr verfügbar`, drops the map
  rows and stops watching. If marking fails the listing stays watched and is retried.
- **No longer matching.** All its messages are deleted and removed from the map; it stays
  watched. When it matches again it is posted fresh through the normal path. This also applies
  to a partial send (some messages mapped, not yet notified). Deleting a channel post in
  comments mode also deletes its automatic forward in the discussion group when it is known
  (not-found and can't-be-deleted errors are ignored). A listing marked as sent whose map is
  empty (post deleted by hand, crash before `clear_post`) has its send progress reset first and
  is then judged normally.
- **Undeletable messages.** `deleteMessage` answers 400 "message can't be deleted" for old
  messages (48 h limit in private chats and basic groups) or without the delete right in a
  channel. That is terminal, not an error: the message is edited best effort (failures
  ignored) to `❌ Passt nicht mehr zum Filter` (listing deleted; caption for photos, text
  otherwise) or `–` (surplus description chunk), dropped from the map, and the operation goes
  on. Such messages stay visible in the chat. Surplus photos are only dropped from the map. The album merge differs: if a tail message
  cannot be deleted, deletion stops there; that message and all before it stay in the chat
  and in the map (never dropped, that would duplicate photos), are edited in place if changed,
  and only the photos after them are sent as one album. "message to delete not found" counts as
  deleted; a channel post's forward is deleted only after the post itself is gone.

## State (SQLite)

- Table of seen listings: `search_name`, `ad_id`, description hash, matched/notified flag,
  timestamps.
- Table `messages`: the message map above; table `heart_users`: who hearted which message
  (groups / private chats). `listings` also stores the URL and the watched flag;
  existing databases are migrated in place.
- Table `known_chats`: chats the bot was reported in (id, kind, title, linked group, usable flag, last check result as JSON, where its report message is, remembered flag). See ADR 0003.
- Notify **once per listing per search**.
- A listing that did not match is re-evaluated if its description hash changes; if it
  now matches, notify.
- **First run of a search** (no state for it): seed seen listings silently, fetching a few
  result pages. Unless `backfill: true`, in which case current matches are notified.

## Known chats

`tgpost/check.py` holds one rights check, `inspect_chat`, returning a `ChatCheck` (status, rights, linked group, list of problems). The startup check and the Admin chat report both use it. The listener asks for `my_chat_member` in `allowed_updates` (one identical list for every getUpdates call) and hands those updates to `watcher/chatreport.py`, which checks the chat, stores it in `known_chats`, and sends or edits (`editMessageText`) the report in the Admin chat. Without an Admin chat the chat is only stored; `ChatReporter.report_unreported` reports every Known chat without a report in the new Admin chat right after a claim. Buttons: use as default (`default_chat_id` setting), remember, ignore (confirm, `leaveChat`, forget; refused while `users_of` is non-empty, at the first press and at Confirm, like Forget: `refuse_in_use`). If a chat in use by a Watch or as the default becomes unusable, the Admin chat gets a warning naming the Watches; nothing is paused.

`/addchat` replies with the guide (deep links built from the bot's username). A message in the Admin chat that is a bare `@username`, or a forwarded channel post (`forward_origin` of type `channel`; not the deprecated `forward_from_chat`), is resolved with `getChat` and goes through the same check, storage and report as a `my_chat_member` update (`ChatReporter.report_pasted`), so it works also when no update arrived.

`/chats` (`chatreport.list_chats`) lists every Known chat as one message with [Set default] (usable chats only) and [Forget]. Both reuse the report's logic: `users_of` for what uses a chat (Watches of every Source, `all_sections()`, switched off or not), `apply_default` for the default (stored setting, then `chats_changed()` so Watches without a `chat_id` follow it from their next cycle). Forget is refused while `users_of` is non-empty; otherwise it deletes the `known_chats` row and the bot stays in the chat. The default chat is not in `/export` (only Source sections are).

The Menu (`menu.py`) is the button front of the Admin commands: callback data `m:<screen>:<args>`, one message edited in place (`AdminContext.show`). A `Menu` holds registries later screens extend: `screen`, `watch_screen`, `watch_action` (returns a note, the card is redrawn with it), `action`, `card_section(order)` / `screen_section(screen, order)` for button rows of the card and other Watch screens (the Match screen), `watch_prompt` (a press that asks for text, returning an `Ask` whose `apply` gets the reply and returns `Done(note)` or raises `Refused` / `ConfigError`) and `prompt_action` (a button on a prompt, e.g. Clear); the card's field list comes from `SourceSpec.card_fields` (`CardField`), its single-value buttons from `SourceSpec.value_fields` (`ValueField`: code, path, text or number, group `search` / `filters` / `match`, `required`). Toggles and choices are declared the same way: `SourceSpec.toggle_fields` (`ToggleField`: code, label, path, group `filters` / `delivery`; one press flips and saves, the card is redrawn with the note) and `SourceSpec.multi_fields` (`MultiField`: options in display order, default subset, group; opens a screen of ✅/⬜ options that stays on screen after each press, refuses an empty selection with a toast by raising `Refused` from a `watch_screen` handler, and has [Default] clearing the key). Term lists are declared the same way: `SourceSpec.term_fields` (`TermField`: code, full label, short button label, path, group `match` = a button on the Match screen) and `SourceSpec.term_groups` (`TermGroup`: a `<label> ▸` card button opening a screen with its `TermField`s, e.g. mydealz Groups / Merchants with Include and Exclude). A list screen shows each term as a [❌ term] button (callback refers to the term by index, label shortened at 40 chars; the press re-reads the Watch and answers "already gone" when the index no longer exists), [Add] (a prompt: comma-separated, duplicates ignored case-insensitively) and [Clear all]; an emptied list removes its key and any empty block, and the change is saved through `save_watch`, so the Source's check refuses e.g. a term both included and excluded. Categories: `SourceSpec.categories` (`CategoryField`: the paths of the include and exclude id lists; None for mydealz) adds a `Categories ▸` card button; the screens (`ct`, `cb` browse a level, `cs` include/exclude the level, `cd` remove, `ca` add by id, `cx` Clear all: both id lists) read the tree through `SourceControl.category_tree` (the running Source's client and back-off like `suggest_places`; `CategoryNode`) cached per Source in the `Menu` for the process's life (a failed fetch is not cached) and save through `save_watch`, so the Source's own check refuses unknown ids and overlaps. Reply prompts: `AdminContext.ask(text, on_reply)` sends the prompt (inline [Cancel]; Telegram allows one reply markup per message, so no ForceReply) and registers it in the Dispatcher's `Prompts` (`prompts.py`: in memory, keyed by the prompt's message id, 1 hour, injectable clock); A prompt belongs to the Menu message it was asked from (`card_id`) and remembers the screen that message showed (`AdminContext.screen`, set by `Menu.handle`: screen name plus Source and token, so a toggle's redraw of the card is the same screen). `AdminContext.show` is the one place that notices the user leaving: editing a message to another screen, or a command opening a new Menu message, deletes the prompts asked from the old screen (best effort) and drops them from `Prompts`; asking from a card again replaces its older prompt, and deleting a card drops its prompts. Buttons on the prompt itself (Cancel, Clear, place picks) are not leaving. `Dispatcher.handle_message` routes a reply to the bot's message, or in a private chat a plain non-command message, to the pending prompt (`ctx.prompt`, `ctx.reply_id`), otherwise a reply to a bot message gets the "expired" answer. Adding: `SourceSpec.new_fields` lists the `value_fields` (by code) a new Watch needs besides its name (Kleinanzeigen `term`, mydealz none); [Add Watch] / `/add` open the Source buttons (`add`, `as`), `_ask_new` asks the name then each of those fields with `AdminContext.ask` (a reply moves on, an invalid one repeats the prompt), and `watchops.add_watch` runs the `/add` checks (`check_watch`), stores the Watch and pauses it. A paused Watch whose `SourceSpec.first_run_pending` (no seeded row, no pending quiet re-seed; read through `WatchStore.first_run_pending`, on the store's own connection) is true shows [▶ Start] (`st`, `sg`) instead of Resume: `watchops.start_watch` sets or removes `backfill`, then resumes it. `watchops.save_watch` (check, store, `Reseed` for `fetch_keys`), `with_value` (set or clear a nested key, pruning empty blocks) and `rename_watch` (shared with `/rename`) do the changes. Location: `SourceSpec.location` (`LocationField`: the Watch's label, id and radius keys and the valid radii; None for mydealz) adds [Location] / [Radius] to the card (order 11). [Location] asks for a city with `AdminContext.ask`; the reply goes to `SourceControl.suggest_places(source, query)` (the Orchestrator asks the running Source, or one built from the stored section; `Source.suggest_places` uses the Source's own client and back-off, like `check_watch`; for Kleinanzeigen `ka_crawler.location.suggest_locations`, which `resolve_locations` shares), the places (`source.Place`) are sent as buttons and remembered in the Menu's `_offers` (key in the callback data, last 20 kept; an older list answers "expired"). A pick saves label, id and radius through `save_watch` (a fetch change, so a reseed); without a radius it first shows the radius buttons. A `ConfigError` raised by a Watch screen, action or prompt handler is answered like `Refused`: a toast, nothing saved. The Admin chat's own sends and edits go through the hub unpaced (`paced=False` on the Poster; only channel posts keep the 2 s gap). A toggle switched off removes its key (`with_value(..., None)`). Every press re-reads the Watch by `(source, token)`; a missing one shows "This Watch no longer exists.". `/list` and `/edit` open the Watches screen, `/edit <name>` the card; Pause/Resume and Post current matches share `watchops.py` with the old buttons. The command list is registered with `setMyCommands` (`Dispatcher.command_order`, `listener.register_commands`) for the Admin chat at start and on a claim. The Settings screen is declared per Source (`SettingField` in `sources.py`: key, default, unit) and typed by reply prompts like Watch fields; `save_settings` in `watchops.py` (check, store, `control.changed`) is shared with `/settings <source> <YAML>`.

A shown Watch has [Chat] in its Delivery row beside Backfill (`chgchat` lists the usable Known chats by title plus "default"; `setchat` saves the choice with edit semantics: chat check, `upsert_watch`, `changed(source)` with no `Reseed`, since `chat_id` is not a fetch key). `/list` and the shown Watch label a `chat_id` with `chat_label` (the Known chat's title, else the id). `/add`, `/edit` and `/import` resolve a `chat_id: "@username"` to the numeric id before anything else (`chatreport.resolve_username`, `getChat` through `AdminContext.lookup`); the stored and exported YAML is numeric, and an unresolvable name refuses the whole command.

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
