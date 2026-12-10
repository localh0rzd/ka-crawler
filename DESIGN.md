# ka-crawler — Design

Watches Kleinanzeigen (kleinanzeigen.de) searches around a city and sends a Telegram
notification (photos, full description, link) when a listing matches a configured filter.

Status: design agreed 2026-12-02, not yet implemented.

## Stack & runtime

- Python 3.12, `httpx` (HTTP), `selectolax` (HTML parsing), SQLite (state).
- Telegram via plain Bot API calls over `httpx` — no bot framework (we only send).
- Single **long-running process**, deployed as a systemd service with `Restart=always`
  on an always-on home machine (home server / Pi). Alternatively a Docker image with an
  example docker compose file (state volume, token via env file,
  `restart: unless-stopped`). Home IPs are far less likely to be
  blocked than VPS/datacenter IPs.
- Bot token from env var (`TELEGRAM_BOT_TOKEN`). There is no config file: the process starts from the token and the state file (`--db` / `WATCHER_DB`) only. The Admin chat and default chat live in the state file (`chat_settings` table; ADR 0003), set by `/claim` and `/chats`. While there is no Admin chat the start logs a Setup code (`watcher.setupcode`, memory only, 1 hour, single-use, valid in any chat). Any message from a chat that is not the Admin chat (not a channel) also logs a code bound to that chat (`SetupCodes.issue_for`: one per chat per hour, 10 per hour overall, beyond that a debug log only) and gets one neutral reply; the same holds while an Admin chat exists. A group asks only with a bot command (a text starting with `/`); other group messages are ignored (debug log, no reply, no budget). `/claim <code>` from a private chat or group stores it as the Admin chat (moving it when one exists: the old chat gets a best-effort notice, the move stands regardless) and `SourceControl.chats_changed()` applies it live (warnings, and a reload of running Sources, whose builder reads the chats from the database). A Watch without `chat_id` posts to the default chat, or to the Admin chat when none is set. Watches and Source settings live in the SQLite state file (ADR 0002), managed from the Admin chat, and apply live: the Orchestrator (`changed(source, *changes)`) starts a Source that should now run (Telegram check + `prepare` in its own thread), stops one that should not, and hands a running Source's session the new section plus one-shot `Change`s (`Reseed`, `Forget`, ...) between two cycles (`SourceSession.apply_changes`). A cycle that is running when a change arrives is cut short at its next checkpoint (`SourceContext.should_stop` is true while a change waits, `stop_reason` says "settings changed" rather than "shutting down"): between searches, result pages and items, never mid-send. What it did not finish stays pending: a first run (backfill) is not marked seeded, the cut search is not marked polled, a "Post current matches" pass stays pending, and the next cycle continues under the new settings without posting again what was posted. A `Reseed` of a Watch whose first run is unfinished keeps its backfill (no quiet marker) and the items it already posted.
- `--once` flag: run one poll cycle as a dry run, printing matches instead of sending (no token
  needed; if one is set, the startup validation below runs first). The Watches are read from the
  state file, which is only read; a missing or Watch-less state file is a configuration error
  (exit 2, "no Watches in <file>").
- **Startup validation** (`telegram_check.py`; with `--once` only if `TELEGRAM_BOT_TOKEN` is
  set, else a warning): right after the token and the state file have been read (read-only), before any
  Kleinanzeigen request or creating or writing the state file, `getMe`, `getWebhookInfo` and, per distinct chat (default, search and
  admin chats, read from the database), `getChat` plus a rights check (`sendChatAction` for private chats,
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

## Watch layout (YAML)

The layout `/add`, `/edit`, `/import`, `/export` and `/settings` read and write (the Watches are
stored in SQLite; there is no config file). A Kleinanzeigen Watch:

```yaml
searches:
  - name: rennrad-leipzig
    term: rennrad
    # location, location_id and radius_km all omitted: search all of Germany
    location: Leipzig            # resolved once at startup, logged as "Leipzig → 4233 (Leipzig - Sachsen)"
    location_id: 4233            # optional explicit override
    radius_km: 10                # must be one of 5/10/20/30/50/100/150/200
    chat_id: 123456789           # optional, defaults to the default chat
    private_only: false          # optional, skip commercial sellers
    price_required: false        # optional, skip listings whose price has no amount ("VB" alone, none; "Zu verschenken" counts as priced)
    shipping: any                # optional: any (default) | shippable | pickup_only
    ad_type: any                 # optional: any (default) | offer (Angebote) | seek (Gesuche)
    backfill: false              # optional, notify about existing matches on first run
    match:                       # all fields optional; case-insensitive; title and full description, searched separately
      all: ["unbenutzt"]         # every term must appear
      any: ["OVP", "originalverpackt"]  # at least one must appear
      none: ["defekt", "bastler"]       # reject if any appears
      regex: "\\b(52|54) ?cm\\b"
      in: {all: title, none: either}    # optional: where each matcher looks: title | description | both | either (default)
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
  filter; dedup handles repeated TOP ads. `private_only` excludes commercial sellers. `price_required` excludes listings whose price has no amount ("VB" alone, empty) but keeps "Zu verschenken"; it is judged on the listing page (where the price is read), and being a filter it never reseeds. `shipping` reads the listing page's
  `.boxedarticle--details--shipping` span ("Versand möglich", "Nur Abholung", blank or absent;
  the "Versand möglich" tags of recommended ads are ignored): `shippable` drops listings that say
  "Nur Abholung", `pickup_only` keeps only those; blank or absent counts as no marker.
  `ad_type` is filtered by the site through a URL path segment, so nothing is checked locally:
  `offer` / `seek` add `anzeige:angebote` / `anzeige:gesuche` after the city and before the page
  segment (`/s-leipzig/anzeige:gesuche/seite:2/<term>/k0c..l..r..`; without a city
  `/s-anzeige:gesuche/seite:2/<term>/k0`). It is a fetch key: changing it seeds the Watch again.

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
   as its URL shows an allowed category. A hearted (watched) listing is refreshed by the Hearted pass (see Recheck)
   but `_refresh` calls `matches(..., check_category=False)`, so a category or config change never
   deletes it; the other rules still apply.
2. For each listing ID not yet seen (or seen-but-changed, see state), fetch the listing page,
   with 2–5 s randomized delay between requests.
3. Parse title, price, seller type, full description, photo URLs.
4. Evaluate the `match` rule.
5. On match → send Telegram notification, record as notified.

## Telegram notification

Limits: album ≤ 10 photos, caption ≤ 1024 chars, text message ≤ 4096 chars.
Formatting in Post texts: tgpost does not use `parse_mode`; `bold()` / `strike()` wrap a part
in control characters (`BOLD_START/END` `\x0e\x0f`, `STRIKE_START/END` `\x10\x11`) that stay in the
stored text (so comparisons see them) and `tgpost.post.entities` turns into `bold` /
`strikethrough` entities with UTF-16 offsets when `Poster._call` sends or edits a text or caption
(also media captions); `plain()` strips them for console output. The two kinds may nest. The
markers count in length measurements (a little conservative). mydealz shows the Streichpreis
(the Thread's `nextBestPrice`, 0 or null = none) struck through: `19,99 € ~~29,99 €~~ -33 %`.
Change notices show prices unformatted.

1. `sendMediaGroup` with up to 10 photos; caption = title, price, location, link, then the
   **Match reason** line `🎯 Treffer: unbenutzt · ovp · „54 cm“` (the Match rule's `all` terms,
   then `any` terms as configured, then distinct regex finds as found; `none` never shown; no line
   for an empty Match rule; a term or regex find hit only inside a longer word shows that whole
   word as found, the hit part in bold via caption entities). It is the last line, never cuts the base caption (shortened with `…`
   or dropped when there is no room), is recomputed on every update, and a change of it alone
   sends no Change notice. The dry run (`--once`) prints it too.
   The Hearted copy shows one `🎯 <Watch>: …` line per Watch that still matches (a single Watch:
   plain `🎯 Treffer: …`); a Watch that no longer matches loses its line.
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
  one. **Hearts belong to the item, not to the Post.** *Hearted* is a property of (source,
  item id): a listing that two searches posted has two Posts, and it is watched while a message of
  *any* of them carries a heart (`PostStore.is_item_hearted`; `set_hearted` / `set_user_heart`
  report that item-level answer, so one un-hearted Post does not stop the item while another is
  still hearted). Un-hearting the last hearted message of the last Post unwatches the listing.
  The flag survives a delete for no longer matching. Dry run polls no reactions.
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
- **Recheck.** Hearted listings are re-checked by a **Hearted pass** of their own, after the
  searches of a cycle, on its own schedule: `kleinanzeigen.hearted_interval` seconds (jittered
  like `interval`; not set means the value of `interval`; minimum 60). The schedule is not that
  of any search, so a Hearted listing is re-checked on time even when its search is not due.
  The pass takes every followed listing from the store (`Store.followed`), whichever search
  posted it, and fetches it from its stored URL. A listing is fetched at most once per cycle
  however it came up (the results page of a search that brought it along, several searches that
  posted it, the pass): the runner remembers what it refreshed this cycle. That one fetch brings
  every Post of it up to date: the update, the Gone marker and a delete for no longer matching
  apply to each search that posted the listing (`Store.followers`). A search that only rejected
  the listing is not a follower. A block backs the Hearted pass off like a search (the same
  `backoff_max`). Non-hearted listings are never re-fetched. The start-of-run resync
  (`resync_watched`) agrees with the Message map at item level.
- **Following outlives the Watch.** A Hearted item stays followed whatever happens to its Watch.
  An *unconfigured* Watch (paused or removed: not in the Source's config) is edit-only for its
  Posts: they are re-checked and edited in the chat the Message map names (`PostStore.chat_of`),
  but never judged for matching, never deleted for no longer matching and never re-posted. Removing a Watch
  forgets its own rows (`forget_search` / `forget_mydealz_watch` with `keep_followed=True`,
  `tgpost.forget_watch(keep_hearted=True)`) but keeps the listing records, `ka_hearted` /
  `md_hearted` rows, Message map, hearts and forwards of its Hearted items; the confirmation
  names their count ("3 Hearted items stay followed"). Renaming a Watch still moves everything.
  A Source keeps running while it has Watches or followed items (`Orchestrator._has_work`);
  Kleinanzeigen's Hearted pass and mydealz's recheck run with no Watch at all. A Thread with no
  Post in the Message map is marked checked and not edited.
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
- **Change notices.** An edit does not notify, so what matters on a Hearted item is also told
  in a new message that replies to the item's Post: the title, then one line per change. Each
  Source decides which changes count; everything else (title, description, photos, location,
  Temperature) is only edited in. Kleinanzeigen: the price in either direction (`💶 120 € → 90 €`),
  Reserviert turning on (`⏳ Reserviert`) or off (`✅ wieder verfügbar`), gone. mydealz: the price,
  Expired turning on (`❌ Abgelaufen`) or off (`✅ wieder verfügbar`), gone (deleted, or Expired for
  longer than `expired_watch_days`). Several changes found by one re-check give one notice. The
  text is built in `tgpost.notice` (`change_notice`, `price_change` and the shared phrases); the
  Source lists the changes. `Poster.reply_to_post(..., in_channel=False)` sends it; with
  `in_channel=True` it replies to the channel message instead of the comment thread (what the
  Hearted copy needs). The state file keeps what the Post last showed (Kleinanzeigen: `title`,
  `price_text`, `reserved` on the listing; mydealz: `md_hearted.notice_price`, with
  `expired_since` for Expired), so the first re-check after a restart tells only what changed
  since the last notice; a NULL baseline (a state file from before Change notices) is only
  recorded. The baseline moves on only after the notice was sent, so a failed send is retried at
  the next re-check. A Hearted item whose Post was deleted for not matching is posted again in its
  Watch's chat first, and the notice replies to that; that Post is then kept (saved `matched=0,
  notified=1`: later passes edit it like a Post of a paused Watch and do not delete it for not
  matching again). While the copy is begun but not sent in full the notice waits (baseline
  kept) and goes to the copy. Gone: the notice goes out before the Posts are marked and the
  Message map dropped, and ends following. It is told once: `ka_hearted.gone_told` /
  `md_hearted.gone_told` is set as soon as it was sent, so a marking that fails afterwards (or
  a crash) does not repeat it. An item with no Post in the Message map (Kleinanzeigen: deleted
  for not matching, no Hearted chat) gets a plain message in the chat of its first configured
  Watch (title, gone, link; a gone listing cannot be posted again in full, so this deviates from
  spec decision 2); without a configured Watch it just ends. A copy record begun but not sent
  in full, or marked just before a crash, is ended (`HeartedCopies.end`) when the item is gone.
- **Hearted copy.** With a Hearted chat set (`SourceContext.hearted_chat`, read fresh from the
  settings; `run_cycle` / `run_recheck` take it as `hearted_chat`), a Hearted item is reposted
  in full there (`tgpost.copies.HeartedCopies`): the same Post layout, in Comments mode the
  caption in the channel and the body in the discussion group, plus a line `🔎 <Source>:
  <Watch>, <Watch>` naming every Watch the item came from. The copy is a Post of its own in the
  Message map under the key `copy_key(source, item, chat)` (a reserved Watch name
  `\x1fhearted:<chat id>`, so it never counts as a Watch and `posts_of_item` leaves it out): one per
  (Source, item, Hearted chat), the chat stored with it, so a copy in a former Hearted chat is
  left alone and a new chat gets its own. Once it exists it is the only Post of the item that is
  edited (originals are not touched, not even when the item stops matching, and not
  re-posted) and Change notices (and the gone notice) reply to it: `reply_to_post(...,
  in_channel=True)`, in the channel itself, not the comments. The original gets one marker
  `❤ → Merkliste <t.me link to the copy>` in front of its caption (`Poster.mark_post`; the link
  only for `-100…` chat ids), best effort and once: a failure is logged and not retried.
  Hearting a second Watch's Post of an item that has a copy makes no second copy: the Post is
  marked with the link and its Watch is added to the copy's line (the list only grows; a
  removed Watch's name stays). An item that stops matching keeps its copy and goes on being
  updated; it stays followed through the copy (`resync_watched` / `resync_hearts` exempt items
  with a copy message). An item whose original was deleted for not matching still gets a copy:
  `HeartedCopies.sync` / `pending` take `followed_by`, the Watches that follow the item without
  an original in the Message map (Kleinanzeigen passes them from its listing records), and name
  them on the copy. Gone is told to the copy and marks it (`❌ Nicht mehr verfügbar`, also for a
  mydealz Thread deleted or Expired too long; the originals keep `❌ Gelöscht` / `❌ Abgelaufen`).
  A removed Watch's followed items stay under the reserved name `\x1fremoved:<name>`
  (`removed_watch`, shown as `<name>` by `display_watch`), so renaming or adding a Watch of
  that name neither wipes nor adopts them; a queued heart of such an item is not dropped. Crash safety: the table
  `hearted_copies` (`source, item_id, chat_id, watches, marked, done`) stores the intent before
  anything is sent; `send_post` keeps its progress and the Message map per request; `done` is set
  once it returns. After a crash the same key resumes from the stored progress: no second copy,
  nothing lost, and until `done` the originals are left alone and notices fall back to them.
  Kleinanzeigen: the Hearted pass also runs while a copy is pending, whatever `hearted_interval`
  says. mydealz: a heart makes the Thread due at once. Without a Hearted chat nothing changes.
  **💩 to dismiss.** A 💩 on any message of a Watch's own Post (not a copy; channel count or a
  user's `message_reaction`, also on the forward or a description comment in the discussion
  group) dismisses the item for that Watch: `PostStore.dismiss_post` records the intent in the
  `dismissed` table (`source, watch, item_id, done`; created in place for old files), clears the
  Post's hearts and stops the copy when the item is no longer hearted overall. The Source's turn
  deletes the Post later (`TelegramHub.end_dismissed` via `call_as`, on every pass of the Source's loop before the due check: `Poster` reports a new dismissal through `on_dismissed(key)` → the hub → `Orchestrator._source_dismissed`, which wakes the Source's thread (or starts a Source that has no thread, through `changed`), so the delete does not wait for the poll interval;
  `Poster.end_dismissed`: the whole Post, else a marker where Telegram refuses; the hub takes
  its lock one Post at a time) and keeps the row, so the item is never posted, rechecked, edited
  or announced again for that Watch. Other Watches' Posts of the item are untouched. A heart on
  a dismissed Post is ignored (`set_hearted` / `set_user_heart`); `finish_dismissal` reports
  the item as un-hearted (and stops its copy) if it still carried one. Any 💩 present on a
  channel Post (a `message_reaction_count` with a 💩 total above 0 on one of its messages)
  dismisses it: the total is not compared with an earlier one, because Telegram groups count
  updates and a removed-and-re-added 💩 may never show as a rise. We accept that a stray old 💩
  dismisses the Post at its next reaction update. The last total is still kept
  (`messages.poo_seen`). At start, before the Sources launch, `Poster.repair_swallowed_poos`
  dismisses every undismissed Post with a message whose `poo_seen` is above 0 (swallowed by an
  older rising-only rule; logged per Post, hearts reported), so the Sources delete them. `rename_watch` renames the rows;
  `forget_watch` drops the finished ones, but a Post dismissed and not yet deleted moves with
  its messages under the reserved removed name, so its Source still deletes it. No
  rights-check change: the Hearted checks already report a missing delete right or 💩; a Watch
  chat without 💩 allowed simply cannot be reacted to.
  **Buttons (the main way; reactions stay the fallback).** Channel reaction updates arrive
  minutes late, callback queries at once. Right before each Watch's Post in its target chat (not
  before a Hearted copy; old Posts get none) the Poster sends one message showing the Post's title
  (the caption's first line, padded with U+2800 blanks to 32 characters so the keyboard is not
  cut narrow; `Angebot` without a title). It is the one message of the Post that notifies: the
  Post's own messages after it go with `disable_notification`, so the notification names the
  offer (without an Admin chat there is no button message and the Post notifies as before). It
  carries an inline keyboard `🗑 Löschen` (`post:del`) and `❤ Merken`
  (`post:heart`; `❤ Gemerkt` while the item is Hearted). It is a Message map row of role
  `buttons`, so every deletion of the Post (dismissal, filter mismatch, `mark_gone`) deletes it,
  a reaction on it counts for the Post, and `update_post` / `reply_to_post` (which only walk
  album, header, desc and extra rows: `Poster._content`) never edit it. A Post counts as posted
  only through its content rows (`PostStore.is_posted`, used by the Kleinanzeigen cycle and
  `_followed_by`): a leftover button row never keeps a Post from being sent again, and when the
  last content row is dropped (`_forget`: a message found gone on an edit, or deleted) the
  button message is deleted with it. It is sent in `send_post` first, only while nothing of the
  Post was sent (a resumed send finds its row and sends no second one). A send failure is logged, not raised. Comments mode: Telegram
  forwards the button message into the discussion group; `_record_update` deletes that forward
  when it sees it (the origin is a `buttons` row; no `forwards` row is kept; a failure is
  logged) while the forward of the main post is recorded as before; the bot needs the delete
  right there. Callbacks: the Poster handles `callback_query` with the data `post:del` /
  `post:heart` (it needs `admin_chat`, given by the Orchestrator through the hub; without it no
  buttons are sent and every callback goes to `on_update` as before) and passes all others on to
  `on_update` (the Admin chat menu). Authorization: only members of the Admin chat
  (`Poster._may_press`; the Orchestrator's live `admin_chat_id`): a private Admin chat has the
  user's id, so the user must equal it; for a group `getChatMember` is asked and the answer kept
  60 s per (Admin chat, user), so moving the Admin chat takes effect at once (a failure refuses). Others get `answerCallbackQuery` "Nicht erlaubt" with
  `show_alert` and nothing happens. Every query is answered, even a malformed one or one whose
  handling failed ("Nicht mehr da"; the failure is logged): the press handling never raises out of
  `_record_update`. `_poll_updates` moves the offset past an update before recording it (the
  recording makes requests whose retry sleeps release the hub lock, so another poll could
  otherwise handle the same press again) and puts it back only when the recording fails with
  an exception (a storage error: the update is delivered again).
  🗑 is the 💩 dismissal on the button message (`_dismiss`: record, `on_dismissed` wake, the
  Source deletes the whole Post at once) and answers "Gelöscht" (on an already dismissed Post it
  only answers). ❤ toggles: when the item is
  not Hearted the button heart is recorded (`PostStore.set_button_heart`: the `button_heart`
  column of the button row, apart from the reaction state `hearted` / `heart_users`, so a
  reaction total or a user removing their own ❤ on the ⬆ message cannot take it off;
  `is_item_hearted` and the Sources' `resync_hearts` count either), reported through
  `on_hearted` like a reaction; on a dismissed Post it does nothing and answers "Nicht mehr da";
  when the item is Hearted (by any message of any Post of the
  item) `PostStore.clear_hearts` takes every heart off the item (stopping its copy), marks the
  messages that carried one `heart_stale`, and reports `(key, False)`. A reaction total still
  showing on the channel post therefore does not heart it again until it was 0 (a user's ❤ in a
  group does). `_report` also syncs the labels (`editMessageReplyMarkup`, one edit per Post of
  the item whose label differs from the remembered one; the remembered label is set only after a successful edit, or on "message is not modified"
  (success, debug log); other failures are logged and tried again at the next change) after every heart news from any path. Everything runs inline in the
  listener's hub call (lock held), like reactions: only requests and store writes, no Source
  work. A Hearted state that changes inside a Source (item gone, stopped there) does not edit the
  labels; the next tap or reaction does.
  **Stopping.** A 💩 on any message of the copy (channel count `message_reaction_count`, or a
  user's `message_reaction` in a group; `PostStore.stop_copy`) clears every heart of the item and
  marks the copy's row `stopped`; taking the last heart off the originals does the same
  (`set_hearted` sets `stopped` when the item's hearted flag goes from set to cleared and a copy
  exists). A ❤ on a copy message is ignored (`set_hearted` / `set_user_heart` return None for copy
  rows), as is a no-change reaction on an item whose originals are gone. A 💩 on a copy in a
  former Hearted chat is ignored (`Poster` gets the current chat through `hearted_chat`;
  `stop_copy(current_chat=)`). After a 💩 the original's ❤ count does not restart following
  until it has been 0 (`messages.heart_stale`, added in place; a user's heart in a group is a
  new heart). The Source ends a
  stopped copy at its next cycle (`HeartedCopies.end_stopped`: Kleinanzeigen's Hearted pass,
  mydealz's `run_recheck`): `Poster.delete_post`; if Telegram refuses (400/403) the message is
  edited to `✖ Nicht mehr verfolgt` and dropped from the map, other errors retry at the next
  cycle; then `drop_copy` removes the row, so a stopped row is never resumed and a new heart
  makes a new copy (the old marker's link on the original is replaced). A gone item's copy stays,
  marked, and `finish` drops its row (following ends). A copy deleted by hand is noticed when an
  edit of it or a Change notice reply fails with "message not found" (`lost`, or in `sync` the
  head message changing across `update_post`), its row is dropped, and as long as the item is
  Hearted the next sync makes a new copy. `hearted_copies.stopped` is added in place.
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
  (groups / private chats). `listings` also stores the URL; the watched flag is gone from it:
  table `ka_hearted` (`ad_id`) holds one row per Hearted item, whichever searches posted it. A
  search follows an item that is in `ka_hearted` and that it posted (matched or notified).
  Existing databases are migrated in place when the state file is opened: a `watched` column
  becomes one `ka_hearted` row per ad id (Hearted in any search) and is dropped. Mydealz does the
  same with `md_hearted`, one row per Thread (its per-Watch rows are merged: Hearted if any row
  was, stopped if any was, Expired since the earliest); a Thread is re-checked once and every Post
  of it in the Message map is edited, whether its Watch is configured, paused or removed.
- Table `hearted_copies` (tgpost): one row per Hearted copy, see Hearted copy. Created in place with `CREATE TABLE IF NOT EXISTS`; `rename_watch` renames the Watch in its lists.
- Table `known_chats`: chats the bot was reported in (id, kind, title, linked group, usable flag, last check result as JSON, where its report message is, remembered flag). See ADR 0003.
- Notify **once per listing per search**.
- A listing that did not match is re-evaluated if its description hash changes; if it
  now matches, notify.
- **First run of a search** (no state for it): seed seen listings silently, fetching a few
  result pages. Unless `backfill: true`, in which case current matches are notified.

## Known chats

`tgpost/check.py` holds one rights check, `inspect_chat`, returning a `ChatCheck` (status, rights, linked group, list of problems). The startup check and the Admin chat report both use it. The listener asks for `my_chat_member` in `allowed_updates` (one identical list for every getUpdates call) and hands those updates to `watcher/chatreport.py`, which checks the chat, stores it in `known_chats`, and sends or edits (`editMessageText`) the report in the Admin chat. Without an Admin chat the chat is only stored; `ChatReporter.report_unreported` reports every Known chat without a report in the new Admin chat right after a claim. `ChatReporter.report_in_use` (at the listener's start and after a claim) turns every chat in use that is not a Known chat (`chats_in_use`: the default chat, the Hearted chat and Watch `chat_id`s, e.g. set by id before Known chats existed, when no `my_chat_member` ever arrived) into one: `getChat`, check, store, report; one that cannot be resolved is skipped and tried at the next start. A stored check carries the `CHECK_VERSION` it was made with (none: 1); `ChatReporter.recheck_stale`, at the listener's start before the above, checks again every Known chat whose check is from an older version (bumped whenever what a check decides or says changes), stores it and edits its report; chats the bot left are left alone. Buttons: use as default (`default_chat_id` setting), remember, ignore (confirm, `leaveChat`, forget; refused while `users_of` is non-empty, at the first press and at Confirm, like Forget: `refuse_in_use`). If a chat in use by a Watch, as the default or as the Hearted chat becomes unusable, the Admin chat gets a warning naming the Watches; nothing is paused.

The Hearted chat (spec decision 3) is the chat setting `hearted_chat_id` (`HEARTED_CHAT_KEY`; not in `CHAT_KEYS`, the Admin chat and the default chat, so it is never part of an export or import). `inspect_chat` also fills `ChatCheck.hearted_problems`, kept apart from `problems` so a chat that fails them stays usable as a default chat: the bot has the delete right (a channel: `can_delete_messages` of its administrator rights; a group: the same right of an administrator; the creator has it) and ❤ and 💩 are allowed reactions (`available_reactions` of getChat; absent, python-telegram-bot's None, means all are allowed; a list must contain both; the variation selector is ignored; a check stored before this field existed reads as "check it again"). `KnownChat.hearted_usable` = `check.hearted_ok`. `inspect_chat` also records, for a group, the channel it is the discussion group of (`ChatCheck.channel_id`, getChat's `linked_chat_id` of a supergroup; `linked_id` stays the discussion group of a channel; a check stored before the field reads as None). The report adds the reasons ("Can't be the Hearted chat yet. To fix:") and "This is the Hearted chat."; no report button chooses it. It is chosen on the Menu's Hearted chat screen (Settings › Hearted chat: `hc`, `hs` set, `hu` unset) or with `/hearted [id or title | off]`; both go through `chatreport.hearted_refusal` (why a chat cannot be it: gone, not usable, extra checks) and `apply_hearted` (store, `set_remembered`, `chats_changed()`, refresh of the reports of the old and new chat). `users_of` reports `WatchesInChat.hearted`, so Forget, Ignore and Leave refuse it (`refuse_in_use`) and `_update` warns when the Hearted chat stops being usable (`hearted_usable` false after it was true, also for a lost delete right that does not make the chat unusable for Watches). For the Source that posts there: `WatchStore.hearted_chat()` / `Orchestrator.hearted_chat()` return `HeartedChat(chat_id, linked_id)` (the discussion group of its Known chat, for Comments mode); the Orchestrator checks it at startup like a target chat and `chats_changed()` has the Poster `discover` it. A discussion group stands for its channel: choosing a group with a `channel_id` (menu or `/hearted`; the group is checked afresh first, the stored check may predate the field) makes its channel the Hearted chat, so captions are posted in the channel and descriptions as comments in its group (Comments mode, as for a Watch). The channel is the Known chat, or is checked, stored and reported now when it is not one, and goes through `hearted_refusal` itself; if it fails, nothing changes and the reason is given. The Hearted chat screen lists such a group once, as its channel (a Known channel is listed itself; an unknown one as `Channel of "<group>"`). At start (`ChatReporter.repair_hearted`, after `report_in_use`, and after a claim) a stored Hearted chat that is a discussion group is checked afresh and, when its channel passes `hearted_refusal`, the setting moves to the channel, `chats_changed()` and `copy_hearted()` run and the Admin chat gets one message; when the channel cannot be it, the setting stays and the Admin chat is warned with the channel's problems. Copies already in the group stay as copies of a former Hearted chat. Setting or changing it backfills: `apply_hearted` counts the Hearted items without a copy in the chat (`state.copy_backlog`: followed items minus non-stopped copy rows of that chat, per Source), says so in the Admin reply ("N Hearted items are being copied into it, one by one", plus a note that copies in a former Hearted chat stay untouched) and calls `SourceControl.copy_hearted()` (the `Backfill` Change), which wakes each Source: Kleinanzeigen's `due_at` is 0 until the cycle has run its Hearted pass, mydealz's `run_recheck` adds followed Threads with a pending copy to its due list (no limit). Copies go through `HeartedCopies.sync` and the Poster's pacing, intent stored first, so a restart resumes without duplicates. A copy in a former chat is never edited, deleted or replied to; unsetting the chat sends later notices as replies to the originals. The Orchestrator's `_has_work` keeps a Source running while it has followed items or stopped copies of the current Hearted chat to end, even with no Watch left. Items hearted only through a former chat's copy are not backfilled.

`/addchat` replies with the guide (deep links built from the bot's username). A message in the Admin chat that is a bare `@username`, or a forwarded channel post (`forward_origin` of type `channel`; not the deprecated `forward_from_chat`), is resolved with `getChat` and goes through the same check, storage and report as a `my_chat_member` update (`ChatReporter.report_pasted`), so it works also when no update arrived.

`/chats` (`chatreport.list_chats`) lists every Known chat as one message with [Set default] (usable chats only) and [Forget]. Both reuse the report's logic: `users_of` for what uses a chat (Watches of every Source, `all_sections()`, switched off or not), `apply_default` for the default (stored setting, then `chats_changed()` so Watches without a `chat_id` follow it from their next cycle). The list is cleaned up like the Menu: `Prompts.chat_list` holds its message ids, and `AdminContext.retire_chat_list` deletes them (best effort, else strips their keyboards) when a new list is sent, a new Menu message is sent (`say(menu=True)`) or a Menu screen is edited in place (`show`); buttons on an entry edit that entry (`show_entry`) and keep the list. [Chats] on Home leaves Home as the live Menu message and sends the list below it. The Hearted chat and Change chat pickers are single Menu messages (buttons, edited in place) and the `my_chat_member` reports are edited in place, so neither piles up. Forget is refused while `users_of` is non-empty; otherwise it deletes the `known_chats` row and the bot stays in the chat. The default chat is not in `/export` (only Source sections are).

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
- `--once` dry-run of the Watches in the state file, for tuning filters against live data.
