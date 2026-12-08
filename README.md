# watcher

`watcher` is one program that runs your deal watchers and sends you a Telegram message (photos,
full description, link) as soon as something matches your filter. Today it has two Sources:
Kleinanzeigen searches around a city and new Threads on mydealz.de. One bot, one config file, one state file. Design:
`DESIGN.md`.

Run it on an always-on machine at home (home server, Raspberry Pi, NAS). Home IP addresses are
much less likely to be blocked by Kleinanzeigen than VPS/datacenter IPs.

There are two ways to run it:

- [With Docker Compose](#option-a-docker-compose): easiest, only Docker is needed.
- [Without Docker](#option-b-without-docker-python--systemd): Python 3.12+ in a virtualenv,
  optionally as a systemd service.

Both need the same two preparation steps first.

Just want to see it work? Use a [throwaway Docker container](#quick-try-throwaway-docker-container);
its dry run needs no preparation (without a token, Telegram is not checked).

## 1. Create a Telegram bot and claim the Admin chat

1. In Telegram, message [@BotFather](https://t.me/BotFather), send `/newbot` and follow the
   prompts. You get a **bot token** like `123456789:AA...`. Keep it secret.
2. Set `TELEGRAM_BOT_TOKEN` and start the watcher (step 3 and the Docker section below). With no
   Admin chat yet, the start logs a one-time **Setup code**:

   ```
   WARNING Setup: send /claim 7F3K-92QD to @your_bot in the chat that should become the Admin chat
   ```

   Read it from the log (`docker logs <container>`, or the journal).
3. Open a private chat with your bot (or add it to a group) and send `/claim 7F3K-92QD` (in a
   group: `/claim@your_bot 7F3K-92QD`). That chat becomes the **Admin chat**; the bot answers
   with a welcome and the command list, and Watches are added from there with `/add`.

The code lives in memory only, is valid for one hour and works once; restart the watcher for a
new one. A wrong or expired code gets no reply. Channels cannot be the Admin chat. The code is
never sent to Telegram.

### Recovery, and moving the Admin chat (for example to a group)

There is one mechanism for both: **write to the bot from the chat that should become the Admin
chat**, whatever you write (`/start` will do). The watcher logs a fresh code bound to that chat:

```
WARNING Setup: chat "Family" (id -1001234567890) asked for access. Send /claim 4HQ2-K81M there to make it the Admin chat.
```

and the chat gets one neutral reply. A private chat asks with any message; a group only with a
bot command (`/start`, `/start@your_bot`, `/claim`), so ordinary talk in a group the bot is in
is ignored and never triggers a reply ("If you run this bot, the setup code is in its log. Send
/claim <code> here."). Read the code from the log and send `/claim 4HQ2-K81M` there (in a
group: `/claim@your_bot 4HQ2-K81M`). The claim works while an Admin chat exists, too: it moves
the Admin chat at once, and the old Admin chat is told "The Admin chat moved to Family."
(best effort; the move stands even if that message cannot be sent). The old chat is an ordinary
stranger afterwards: its commands are ignored. So to move the Admin chat to a group, add the
bot to the group, write anything there and claim with the code from the log; if the Admin chat
is lost (you left the chat, blocked the bot), do the same from any new chat. Having the log
counts as trust, so there is no `--reset-admin` flag and no `/moveadmin`.

A code works only in the chat it was issued for, for one hour, once. Each chat can get one code
per hour and at most 10 codes are issued per hour overall; requests beyond that are only
logged at debug level and get no reply. A chat that is not the Admin chat gets nothing else
answered.

The token is only ever read from the `TELEGRAM_BOT_TOKEN` environment variable, never from the
config file. (An existing `telegram.admin_chat_id` in the config file still works: it is
imported once and no code is needed.)

## 2. Write the config (optional)

**The config file is optional.** Without one the process starts from `TELEGRAM_BOT_TOKEN` and
the SQLite state file (`--db`); the Admin chat, the default chat, the Watches and the Source
settings all live in that state file. Use a file to seed a first start, as below.

```sh
cp config.example.yaml config.yaml
```

Edit `config.yaml`. It has a `telegram:` section for the one bot all Sources share and, for the
first start, one section per Source. **The Source sections are imported into the SQLite state
file once**, on the first start with a database that has no Watches yet; from then on the
database holds the Watches and Source settings, and any Source section left in `config.yaml` is
ignored (with a warning in the log on every start). **`telegram.admin_chat_id` and
`telegram.default_chat_id` are imported once too**, each when the database has no such chat yet;
later starts ignore them (log warning, plus one warning in the Admin chat). A Source without a
section does not run; with no section at all the process starts and does nothing yet. Put your
chat id into `telegram.default_chat_id` and `telegram.admin_chat_id` (the
admin chat gets warnings when a Source is blocked, the site layout changes or a Source crashes,
at most once per hour per Source), and define your searches under `kleinanzeigen:`:

```yaml
telegram:
  default_chat_id: 123456789
  admin_chat_id: 123456789

kleinanzeigen:
  searches:
    - name: rennrad-leipzig      # used in logs and state
      term: rennrad
      location: Leipzig          # resolved at startup; check the log line "Leipzig → 4233 (...)"
      # location_id: 4233        # optional: force a specific location if the name is ambiguous
      radius_km: 10              # one of 5/10/20/30/50/100/150/200; required with a location
      # Without location and location_id the search covers all of Germany; radius_km must then
      # be left out too (it is an error otherwise). A broad term can bring many new listings:
      # each poll reads up to 5 result pages (25 listings each) until it reaches one it knows.
      private_only: false        # true: skip commercial sellers
      shipping: any              # any | shippable (drop "Nur Abholung") | pickup_only (only those)
      backfill: false            # true: on the first run, also notify about matches already online
      # categories:              # optional, see "Categories" below
      #   include: [210]
      #   exclude: [280]
      match:                     # every part optional; case-insensitive; title + full description
        all: ["unbenutzt"]       # every term must appear
        any: ["OVP", "originalverpackt"]   # at least one must appear
        none: ["defekt", "bastler"]        # reject if any appears
        regex: '\b(52|54) ?cm\b'
        price: {min: 50, max: 300}         # listings without a numeric price ("VB", "Zu verschenken") pass
```

#### mydealz

Add a `mydealz:` section to watch new Threads on https://www.mydealz.de/alles (page 1, newest
first). Every `interval` seconds (default 120, randomised by +-20 %) the Source reads the page,
and every Thread it has not seen is matched against each Watch; a Thread matching several Watches
gets one Post per Watch. A Post is the main image with a caption (title, price with old price or
discount, shipping, merchant, temperature, group, voucher code, link), or a text message when
the Thread has no image, followed by the full description as plain text (HTML converted, entities
unescaped) as a follow-up message, or in the comment thread in comments mode, exactly as for
Kleinanzeigen.

**Downtime and Threads that get hot later.** Besides page 1 of `/alles` the Source reads `/hot`
page 1 every cycle (only if some Watch has `min_temperature`; otherwise it is skipped), and it stores every Thread it sees with the fresh data from the page. A
Thread is judged against each Watch again whenever it is seen and that Watch has not posted it
(or recorded it silently, or turned it down on the `match` rule), so a Thread that was at 10 degrees
when it appeared and is later at 200 on `/hot` is posted then, once, if the Watch has
`min_temperature: 100`; the same goes for a price that changes. A Thread that
was already posted for a Watch is never posted again, whether it is bumped or reposted. A
Thread the Source has never stored before and that only `/hot` shows (not `/alles`) is older than
anything `/alles` showed, so it is recorded silently for every Watch instead of posted (this keeps
the first `/hot` read from posting a day of old hot Deals); a Watch with
`backfill: true` that has never run still posts it. A Thread stored from `/alles` earlier and
hot on `/hot` later is posted as described. Expired Threads (`isExpired` on the page) are never
posted. After
downtime (the process was stopped, or the site unreachable) page 1 of `/alles` may hold no
Thread the Source has seen before. It then reads page 2, 3, ... of `/alles` (2-5 s apart) until a
page holds a known Thread, at most 5 pages per cycle, and posts what it found oldest first. If 5
pages pass without a known Thread a warning is logged (`no known Thread on the first 5 pages of
/alles`) and the Threads older than page 5 are missed. A fresh install does not page; it records
page 1 and `/hot` and goes on. Threads that match only on a later cycle are still limited by
the usual rules: a Watch that starts for the first time records silently what it sees.

```yaml
mydealz:
  interval: 120                # seconds
  recheck_interval: 3600       # seconds between re-checks of a hearted Thread (default 1 h, min 60)
  expired_watch_days: 30       # stop re-checking a Thread that has been expired this long
  watches:
    - name: kopfhoerer         # used in logs and state
      chat_id: 123456789       # optional, defaults to telegram.default_chat_id
      backfill: false          # true: also post what is online on the first run
      match:                   # every part optional; case-insensitive; title + full description
        any: ["sony", "bose"]
        none: ["defekt"]
        price: {min: 10, max: 150}   # EUR, not below 0; a Thread without a price is not excluded
      min_temperature: 100           # only Threads with at least this many degrees
      groups:                        # group url names, e.g. from mydealz.de/gruppe/<name>
        include: ["elektronik", "gaming"]
        exclude: ["reisen"]
      merchants:                     # merchant names, case-insensitive
        include: ["Amazon", "MediaMarkt"]
        exclude: ["Ebay"]
      types: [deal, voucher]         # deal, voucher, discussion (default: deal and voucher)
      free_only: false               # true: price 0 or a 100 % voucher only
      exclude_local: false           # true: skip local Threads that are not national
```

`match` takes the same `all` / `any` / `none` / `regex` / `price` as Kleinanzeigen. The text
parts are applied to the title plus the full description; `price` is checked against the list
page, so it needs no Thread page request. Without `backfill` the first
run of a Watch records the Threads that are online and posts nothing, so you only get new ones.

The other fields are all optional and combine with AND; a Watch without any posts every new
Thread of the default types (Deals and Vouchers, no Discussions). A Thread lacking the value a
rule looks at is only excluded by `include` lists (merchant, group) and `free_only`, never by
`match.price`. Group names are compared with the group url names of the Threads read so far: once at least 200 Threads are stored, a configured name that none of them had is logged as a warning (once per Watch and name per run), since it is most likely a typo. `free_only` counts a Deal with price 0 and a Voucher with price 0 as free, plus (an assumption, not yet seen in real data) a priceless Voucher worth 100 % off; a Discussion is never free. Config errors: an unknown type, a value in both `include` and `exclude` of one field, a
`match.price` with `min` above `max` or below 0, an unknown key (including a Watch-level `price`). Startup logs the rules of every Watch.
The description is read from the Thread page (`/deals/<slug>-<id>`), only for Threads that pass every
other rule of a Watch, at most once per Thread and cycle, with a 2-5 s pause before each request.
A Watch that is seeding its first run silently reads no Thread page. If the Thread page cannot be
read the Thread is not posted and not recorded, so the next cycle tries it again: a block (HTTP
403/429, challenge page) stops the Thread page requests of that cycle and backs off like a blocked
`/alles`; a page without a description is warned about like a layout change (see below).
**Hearted Threads.** React with a heart to a mydealz Post (the bot must be admin of the chat to
read reactions, as for Kleinanzeigen) and its Thread page is re-read once per
`mydealz.recheck_interval` (default 1 h), at most 3 Threads per cycle, oldest check first; after a
service start every Hearted Thread is re-checked once. The Post is edited in place when the title, price, temperature, voucher code, image or description
changed; a changed temperature alone edits the caption. A hearted Post is never deleted because the
Thread no longer matches its Watch. Markers:

- `❌ Abgelaufen` is put in front of the caption when the Thread has expired. It is still re-checked.
- When the Thread is active again the prefix is removed (a Change notice, below, tells it).
- After `mydealz.expired_watch_days` (default 30) expired days the Thread counts as gone: a Change
  notice, the `❌ Abgelaufen` prefix stays and the Thread is no longer re-checked.
- `❌ Gelöscht` replaces it when mydealz removed the Thread (the site answers HTTP 410): a Change
  notice, and it is no longer re-checked.

**Change notices.** An edit does not notify anyone, so the changes that matter on a Hearted item
are also sent as a new message that replies to its Post (in the comments of a channel Post),
opening with the title and listing each change: the price in either direction
(`💶 19,99 € → 9,99 €`), `❌ Abgelaufen` and `✅ wieder verfügbar`, and `❌ Nicht mehr verfügbar`
when the Thread is gone. Temperature, title, description and image changes are only edited in.
Several changes found by one re-check give one notice. What a Post last showed is kept in the
state file, so a restart does not send notices again. Kleinanzeigen does the same for the price,
`⏳ Reserviert` / `✅ wieder verfügbar` and a listing that is gone; if its Post was deleted
because the listing no longer matched, it is posted again first and the notice replies to that.

**Hearted copy.** With a [Hearted chat](#setting-up-the-hearted-chat) set, hearting a Post reposts
the item there in full (photos, description, Comments mode) as its **Hearted copy**, with a line
naming the Source and every Watch it came from. The original gets a one-time `❤ → Merkliste`
marker with a link to the copy and is not edited again; from then on only the copy is kept up to
date and the Change notices reply to it in the Hearted chat (in a channel with comments, in the
channel). Hearting the same item from another Watch makes no second copy: that Post only gets
the marker and the Watch is added to the copy. An item that stops matching keeps its copy. The
copy appears at the Source's next cycle after the heart. Setting the Hearted chat (or changing it) copies all items already Hearted there, paced, and the Admin chat says how many; copies in a former Hearted chat are left as they are, and unsetting the chat sends later notices as replies to the originals. Without a Hearted chat nothing changes.

**Stopping.** Put a **💩** on any message of the copy, or take the ❤ off the original (every
user's, in a group), and the item is no longer followed: at the Source's next cycle the copy is
deleted. If Telegram will not let the bot delete it (a message older than 48 hours in some
chats), it is edited to `✖ Nicht mehr verfolgt` and left alone. A ❤ on the copy itself does
nothing. Hearting the item again later makes a new copy; the old one is never resumed. When the
item is gone (also a mydealz Thread that was deleted or Expired too long), its copy stays, marked
`❌ Nicht mehr verfügbar`, with one notice, and following ends. A 💩 in a former Hearted chat is
ignored, and a ❤ count on a channel post does not restart following after a 💩 until it has
dropped to zero. An item whose post was deleted for not matching still gets its copy. Removing a
Watch does not stop following its Hearted items.
If you delete a copy by hand while the item is still Hearted, the bot notices at its next edit
or notice and makes a new one.

A heart belongs to the Thread, not to one Post: a Thread two Watches posted is re-checked once and
every Post of it is edited. Removing the heart (from every user in a group, and from every Post of
the Thread) stops the re-check. The schedule is kept in the
state database, so it survives a restart. A block while re-checking backs off like a blocked `/alles`.
Tune a Watch against the live site with `watcher --once --source mydealz` (prints matches, sends
nothing, writes no state).

**Warnings to the admin chat (`telegram.admin_chat_id`).** mydealz is judged on its own, so a
problem there never slows Kleinanzeigen down and the other way round. Each kind is sent at most
once per hour for the mydealz Source (without an admin chat it is only logged):

- `mydealz: the site appears to block requests (HTTP 403 from <url>). Backing off.` (or `HTTP 429`,
  or `challenge page`): HTTP 403/429, or a bot-protection page (with any status, e.g. Cloudflare's 503) (e.g. "Just a moment...") instead of
  the Threads. mydealz then backs off exponentially (5 min, 10 min, 20 min, ... up to 6 h) and
  resets after the first normal page. The reCAPTCHA sitekey every normal mydealz page carries does
  not count as a challenge.
- `mydealz: /alles loaded but yielded no Threads. The site layout probably changed.`: the page
  loaded but the parser found no Thread in it. mydealz keeps polling at its normal interval.
- `mydealz: a Thread page loaded without its description (<url>). ...`: the Thread page had no
  description in its data (layout change); Threads that need the description are not posted.
- `mydealz: stopped with <Error>: <message>. Restarting in 60 s.`: the Source thread crashed.

### Full configuration template

Every key the config accepts, with its default. Keys marked *required* must be present (within
a Source section that you use); everything else may be left out. Unknown keys stop the program
at startup. The Source sections are only read on the first start, to be imported into the
database (see above). The bot token is never in the file: set `TELEGRAM_BOT_TOKEN` in the environment.
The whole file is optional.

```yaml
telegram:                           # optional; both keys are imported into the database once
  default_chat_id: 123456789        # optional; number, negative channel id or "@channelname".
                                    # Watches without chat_id post here; without a default chat
                                    # they post to the Admin chat
  admin_chat_id: 123456789          # optional; gets block / layout / crash warnings (max hourly
                                    # per Source). Without it warnings are only logged

kleinanzeigen:                      # optional Source section, imported once into the database
  interval: 300                     # optional; seconds between polls of a search (default 300,
                                    # +-30 % jitter, minimum 60)
  max_pages: 5                      # optional; pages a poll reads while it reaches no known
                                    # listing (default 5, integer >= 1)
  seed_pages: 3                     # optional; pages read on a search's first run (default 3)
  hearted_interval: 300             # optional; seconds between re-checks of Hearted listings
                                    # (default: the value of interval; minimum 60)
  backoff_max: 21600                # optional; longest wait after failures or blocks, seconds
                                    # (default 21600, minimum 300)
  searches:                         # required, at least one
    - name: rennrad-leipzig         # required, unique; used in logs and state
      term: rennrad                 # required; the search term
      location: Leipzig             # optional; city name, resolved at startup
      location_id: 4233             # optional; explicit location id, skips the lookup
      radius_km: 10                 # required with location / location_id, forbidden without;
                                    # one of 5/10/20/30/50/100/150/200. Without any location the
                                    # search covers all of Germany
      chat_id: 123456789            # optional; default telegram.default_chat_id
      private_only: false           # optional; true: skip commercial sellers
      shipping: any                 # optional; any (default), shippable: skip listings that say
                                    # "Nur Abholung", pickup_only: only listings that say so
                                    # (a listing with no shipping marker passes shippable, not
                                    # pickup_only)
      backfill: false               # optional; true: on the first run also notify about matches
                                    # already online (default: record them silently)
      categories:                   # optional; see "Optional: categories"
        include: [210]              # optional; a single id may be written without brackets
        exclude: [280]              # optional; an id must not be in both lists
      match:                        # optional; every part optional; case-insensitive;
                                    # applied to title + full description
        all: ["unbenutzt"]          # every term must appear (a single string is allowed too)
        any: ["OVP", "originalverpackt"]   # at least one must appear
        none: ["defekt", "bastler"] # reject if any appears
        regex: '\b(52|54) ?cm\b'    # must match somewhere (case-insensitive)
        price: {min: 50, max: 300}  # optional, min and max each optional; listings without a
                                    # numeric price ("VB", "Zu verschenken") pass

mydealz:                            # optional Source section
  interval: 120                     # optional; seconds between polls of /alles (default 120,
                                    # minimum 30, each wait randomised by +-20 %)
  recheck_interval: 3600            # optional; seconds between re-reads of a hearted Thread
                                    # (default 3600, minimum 60)
  expired_watch_days: 30            # optional; stop re-checking a Thread expired this many days
                                    # (default 30, above 0)
  watches:                          # required, at least one
    - name: kopfhoerer              # required, unique; used in logs and state
      chat_id: 123456789            # optional; default telegram.default_chat_id
      backfill: false               # optional; true: on the first run also post matches already
                                    # online (default: record them silently)
      match:                        # optional; same as Kleinanzeigen; the text parts are
                                    # applied to title + full description
        all: ["kopfhörer"]
        any: ["sony", "bose"]
        none: ["defekt"]
        regex: '\bANC\b'
        price: {min: 10, max: 150}  # optional; EUR, min and max each optional, not below 0;
                                    # a Thread without a price passes
      min_temperature: 100          # optional; minimum degrees. Only when some watch sets it is
                                    # /hot read each cycle, to catch Threads that get hot later
      groups:                       # optional; group url names (mydealz.de/gruppe/<name>)
        include: ["elektronik", "gaming"]
        exclude: ["reisen"]
      merchants:                    # optional; merchant names, case-insensitive
        include: ["Amazon", "MediaMarkt"]
        exclude: ["Ebay"]
      types: [deal, voucher]        # optional; any of deal, voucher, discussion
                                    # (default [deal, voucher])
      free_only: false              # optional; true: only price 0 or a 100 % voucher
      exclude_local: false          # optional; true: skip local Threads that are not national
```

### One bot for all Sources

Create one bot (step 1) and use it for every Source. Hearts work for the posts of every
Source, and the 2 s gap between channel posts is shared by all of them. Each Source runs in
its own thread on its own schedule, so a slow Kleinanzeigen cycle never delays another Source.
If a Source thread crashes, it is logged, reported to the admin chat and restarted after a pause.

### Optional: categories

`categories` limits a search to Kleinanzeigen categories (`include`) or leaves some out
(`exclude`); both are optional, a single id may be written without brackets. Find an id as the
number after the `c` in the URL of a category page (`.../s-fahrraeder/c217` is 217), or on
<https://www.kleinanzeigen.de/s-kategorien.html>. At startup the category tree is fetched once
(only if some search uses categories) and every id is checked; an unknown id stops the program
with an error.

- A parent id covers all its subcategories.
- The more specific id wins: `include: [210]` with `exclude: [280]` is everything in 210
  except 280. The same id in both lists is an error.
- An included subcategory of an excluded parent is an exception, not a whitelist:
  `exclude: [195]` with `include: [197]` shows everything except category 195, but still its
  subcategory 197. Any other include makes the search a whitelist: only the included
  categories are shown (plus such exceptions).
- If nothing is left (judged by the categories that have no subcategories), startup fails.
- A listing whose URL carries no readable category id passes.

A single include id that is not such an exception is filtered by Kleinanzeigen itself
(`k0c<id>` in the search URL). Several includes, or excludes, are filtered locally: skipped
listings are not opened, but they still appear on the result pages and so count towards the
5 pages read per poll. A listing in a skipped category is stored as seen, so paging still stops
at it. Already posted listings are left alone when they leave the allowed categories. Hearted
ones are re-checked every cycle but ignore the category rule: a category change never deletes
them. Their other rules (private sellers, keywords, price) still apply as usual. At startup the
log says per search whether it is a whitelist ("only the included categories") or a blacklist
("everything except the excluded categories").

Changing `categories` of a search that has already been seeded can notify about older
listings: ones that are newly part of the results (for example after widening a server-side
single include) or were only skipped for their category before are opened and, if they match,
sent. Listings already rejected for other reasons (the `match` rule, `private_only`, `shipping`) are not
re-evaluated unless their title or teaser changes.

### Optional: posting to a channel with the description as comments

Instead of a private chat you can post every matching listing to a Telegram channel: the
photo album is the channel post and the description appears underneath, in the post's comment
thread (where "Leave a comment" sits):

1. Create the channel and link a discussion group to it (channel settings, **Discussion**).
2. Add your bot to the channel as an **administrator** with the **Post messages** right.
3. Add your bot to the discussion group as an **administrator** too, so it may write there.
4. Use the channel's id (negative, like `-1001234567890`) as `telegram.default_chat_id` (imported once) or as a
   search's `chat_id`.
5. Make sure the bot has no webhook set (`curl "https://api.telegram.org/bot<TOKEN>/deleteWebhook"`
   removes one): the crawler reads the forwarded posts with `getUpdates`, which Telegram refuses
   while a webhook is active.

Nothing else is configured. Before doing anything else (before any Kleinanzeigen request and
before the state file is created) the crawler validates the Telegram setup and exits with
status 2 and a clear message if something is wrong: a rejected bot token, Telegram not
reachable, a webhook set for the bot, or a chat where the bot cannot post (not a member, a
private chat that never pressed Start or blocked the bot, a channel without the Post messages
right, a muted or restricted group, a discussion group where the bot is neither an
administrator nor allowed to read all messages). All chat problems are listed together. No test
message is sent. Then it asks Telegram about every target chat and logs what it found, for
example `chat -100... is a channel; descriptions go to its comment thread in -100...`. A
channel without a linked discussion group works too; the description then follows as ordinary
posts in the channel. `--once` (dry run) sends nothing and needs no token: with
`TELEGRAM_BOT_TOKEN` set it runs the same validation first, without it it logs a warning that
the Telegram setup was not checked.

See `config.example.yaml` for all options. Invalid values (unknown city, bad radius, broken
regex, missing fields or token) stop the program at startup with a clear error. A change to
`telegram:` takes effect after a restart. Watches and Source settings are not read from the
file after the first start: they live in the state file, so **back up the state file** (the
`watcher-state` volume with Docker, `/var/lib/watcher/state.db` with systemd) along with
`config.yaml`.

`--once` (dry run) reads the Watches from the database (`--db`, read-only), or from the config
file when the database is missing or has no Watches yet.

**First run:** a new search silently marks all listings currently online as seen, so you are
not flooded. You only get messages for listings that appear afterwards, unless the search has
`backfill: true`.

## Quick try: throwaway Docker container

Only Docker is needed, and nothing is kept: `--rm` deletes the container and its state on exit.
Run from the repository root. The dry run needs neither a bot nor a chat id as long as no
token is set, so you can skip steps 1 and 2.

Build the image and write a small working config:

```sh
docker build -t watcher:throwaway .

cat > /tmp/ka-try.yaml <<'EOF'
telegram:
  default_chat_id: 123456789      # placeholder is fine for a dry run without a token
  admin_chat_id: 123456789

kleinanzeigen:
  searches:
    - name: rennrad-leipzig
      term: rennrad
      location: Leipzig
      radius_km: 10
      backfill: true              # live run: also send matches that are already online
      match:
        none: ["defekt", "bastler"]
        price: {min: 50, max: 1000}
EOF
chmod 644 /tmp/ka-try.yaml        # the container's non-root user must be able to read it
```

Dry run: one cycle against the live site, matches are printed, nothing is sent. It takes a
minute or two because listings are opened with a pause in between:

```sh
docker run --rm -it -e TELEGRAM_BOT_TOKEN -v /tmp/ka-try.yaml:/config/config.yaml:ro \
  watcher:throwaway --once
```

`-e TELEGRAM_BOT_TOKEN` passes the variable on only if it is set in your shell. Without a token
Telegram is not checked (a warning says so) and the placeholder chat id is fine. With a token
exported, the Telegram setup is validated first, so the chat ids must be real, otherwise the
dry run exits with an error.

To get real Telegram messages, put your chat id (step 1) into both `telegram` fields of
`/tmp/ka-try.yaml`, then run it without `--once` and stop it with Ctrl+C:

```sh
export TELEGRAM_BOT_TOKEN='123456789:AA...'
docker run --rm -it -e TELEGRAM_BOT_TOKEN \
  -v /tmp/ka-try.yaml:/config/config.yaml:ro watcher:throwaway
```

With `backfill: true` this immediately sends every current match (easily a dozen or more), and
because the state is thrown away it sends them again on every start. Set it to `false` to
only get listings that appear while the container is running.

Clean up:

```sh
docker rmi watcher:throwaway
rm /tmp/ka-try.yaml
```

## Option A: Docker Compose

Requirements: Docker with the Compose plugin (`docker compose version`).

```sh
cp compose.example.yaml compose.yaml
echo 'TELEGRAM_BOT_TOKEN=123456789:AA...' > .env.watcher
chmod 600 .env.watcher
```

`compose.yaml` can mount `./config.yaml` read-only (optional: a fresh install needs only the
token and the state volume; remove the mount line to start without a file), keeps the SQLite state in the named volume
`watcher-state` (which now also holds your Watches and Source settings: back it up), reads the token from `.env.watcher` and restarts the container
automatically (`restart: unless-stopped`), including after a reboot.

Try your filters first with a dry run. It runs one cycle against the live site and prints the
matches instead of sending them (nothing sent, no state written). The token from
`.env.watcher` is set in the container, so this dry run checks the Telegram setup too:

```sh
docker compose run --rm --build watcher --once
```

Then start it for real:

```sh
docker compose up -d --build
docker compose logs -f        # one summary line per search per cycle
```

Common operations:

```sh
docker compose restart                 # after changing the token or the config file
docker compose up -d --build           # after updating the code (git pull)
docker compose down                    # stop (state volume is kept)
docker compose down -v                 # stop and forget all seen listings AND all Watches
```

The image runs as a non-root user. Inside the container `WATCHER_CONFIG=/config/config.yaml`
and `WATCHER_DB=/data/state.db` point at the mounts.

## Option B: Without Docker (Python + systemd)

Requirements: Python 3.12 or newer with `venv`
(on Debian/Ubuntu/Raspberry Pi OS: `sudo apt install python3 python3-venv`).

### Try it from the checkout

```sh
python3 -m venv .venv
.venv/bin/pip install ./packages/tgpost ./packages/watchconfig ./packages/ka_crawler ./packages/md_crawler ./packages/watcher
export TELEGRAM_BOT_TOKEN='123456789:AA...'

# dry run: one cycle, prints matches, sends nothing, writes no state
.venv/bin/watcher --once -c config.yaml

# run in the foreground until Ctrl+C
.venv/bin/watcher -c config.yaml --db state.db
```

Paths can also be set via `WATCHER_CONFIG` and `WATCHER_DB`.

### Install as a systemd service

Run from the repository root:

```sh
sudo useradd --system --home-dir /opt/watcher --shell /usr/sbin/nologin watcher
sudo mkdir -p /opt/watcher /etc/watcher
sudo python3 -m venv /opt/watcher/.venv
sudo /opt/watcher/.venv/bin/pip install ./packages/tgpost ./packages/watchconfig ./packages/ka_crawler ./packages/md_crawler ./packages/watcher

sudo cp config.yaml /etc/watcher/config.yaml
echo 'TELEGRAM_BOT_TOKEN=123456789:AA...' | sudo tee /etc/watcher/env > /dev/null
sudo chmod 600 /etc/watcher/env

sudo cp deploy/watcher.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now watcher
```

The unit runs as user `watcher`, restarts automatically (`Restart=always`) and keeps its
state in `/var/lib/watcher/state.db` (`StateDirectory=`).

Common operations:

```sh
journalctl -u watcher -f                       # follow the logs
sudo systemctl restart watcher                 # after editing telegram: in /etc/watcher/config.yaml
sudo systemctl stop watcher                    # stop
```

pip copies the code into the venv, so the checkout is not needed at runtime. To update: pull
the new version in the checkout, run `sudo /opt/watcher/.venv/bin/pip install ./packages/tgpost ./packages/watchconfig ./packages/ka_crawler ./packages/md_crawler ./packages/watcher`
from the repository root again and restart the service.

## Admin chat

The Admin chat (`telegram.admin_chat_id` on the first start, imported into the database once and read from there afterwards; a numeric chat id, quoted or not; a `@channelname` cannot be matched against Telegram updates, so commands stay disabled and the start logs a warning) is the chat the watcher takes commands from. It also
receives the warnings (blocked, layout changed, crash). **Anyone in that chat may use the
commands and change things**, so use a private chat with the bot or a group of people you trust.
Messages and buttons from every other chat are ignored (they only ask for a Setup code, see
[recovery](#recovery-and-moving-the-admin-chat-for-example-to-a-group)). Without an Admin chat the watcher only
reads hearts and listens for `/claim <code>` (see [step 1](#1-create-a-telegram-bot-and-claim-the-admin-chat)):
a claim takes effect at once, without a restart, and Watches that have no `chat_id` and there is
no default chat for post to the new Admin chat from their next cycle. A listener thread polls Telegram continuously, so commands are answered within
a few seconds, independent of how often the Sources poll.

The watcher registers this command list with Telegram (`setMyCommands`, scoped to the Admin chat only, in the order below), so the chat's command menu shows it; when the Admin chat moves, the list is registered for the new chat and deleted for the old one.

| Command   | What it does |
| --------- | ------------ |
| `/help`   | Lists the commands. |
| `/list`   | Opens the Watches screen of `/menu`. |
| `/cancel` | Cancels every pending prompt (see *Replying to prompts* under `/menu`) and deletes the command; says "Nothing is waiting for an answer." only when nothing was pending. |
| `/menu` / `/start` | Sends **Home**: buttons **Watches**, **Add Watch**, **Chats**, **Settings**. Home also tells, per Source, how many Watches there are (and how many are paused), the default chat and the Hearted chat (or *not set*). Every press edits that one message in place; the Admin chat has **one live Menu message**: a new Menu message (a command, a finished prompt) deletes the previous one (its buttons are removed when Telegram will not delete it), and the commands that open the Menu (`/menu`, `/start`, `/list`, `/edit`, `/add` and `/settings` without arguments, `/cancel`) are deleted too, if the bot may. Every screen below Home ends with one row: **⬅ Back** (to the parent), **↩ Card** (screens deeper than the card, when Back does not already go there) and **🏠 Menu** (Home). An outdated or invalid button answers with a short toast. **Watches** is one flat list of every Watch tagged by Source (`KA · Rennrad`, `md · Kaffee`), grouped by Source, `⏸` marking a paused Watch, 20 per page with ◀ / ▶; it keeps a *Switch off* / *Switch on* button per Source. A Watch opens its **card**: every field of its Source with the value, `—` when unset or `x (default)`, plus the chat title and the paused state, and the buttons **Pause** / **Resume** (a paused Watch that has never run shows **▶ Start** instead, see *Adding a Watch*), **Post current matches**, **Name** and **More ▸**; **Chat**, next to **Backfill** in the delivery row, opens a screen in place that lists the usable Known chats by title plus **default**, ✅ on the current one (the choice is saved after the same chat check as `/edit`, applies at the next cycle, nothing is posted again). **More ▸** opens **Edit as YAML** (shown in place) and **Remove**, which asks **Confirm remove** in place and then shows the result with **⬅ Watches**. The Source switch on the Watches screen redraws it in place with a note. On/off fields are **toggles** on the card showing ✅ / ⬜ (Kleinanzeigen: **Private only**, **Backfill**; mydealz: **Free only**, **Exclude local**, **Backfill**): one press flips and saves the value (switching one off removes its key from the Watch instead of storing `false`), and the card edits in place with a one-line note (a paused Watch stays paused). Kleinanzeigen also has a **Shipping: any** button next to **Private only** that cycles any → shippable → pickup only → any on each press (the label shows the current value; back at `any` the `shipping` key is removed), saved and noted like a toggle. mydealz **Types ▸** opens a multi-select of **Deal** / **Voucher** / **Discussion**: each press ticks or unticks one and saves; unticking the last one is refused with a toast, and **Default** removes the `types` key (deal and voucher). **Term lists** have a screen each: **Match ▸** has **All ▸**, **Any ▸**, **None ▸** (both Sources) and mydealz has **Groups ▸** and **Merchants ▸** on the card, each with an **Include ▸** and an **Exclude ▸** list. A list shows every term as a **❌ term** button (removes it, saved at once), **Add** (reply with terms separated by commas; duplicates are ignored, case-insensitively) and **Clear all**. An emptied list, and an `include` / `exclude` or `match` block left empty, is removed from the stored Watch. A change is checked like `/edit` does: a term both included and excluded is refused with the reason and a fresh prompt. Single values are changed by **replying to a prompt** (below): **Term** (Kleinanzeigen), **Match ▸** (a screen with **Regex**, **Price min**, **Price max**), **Min temperature** (mydealz) and **Name** (renames like `/rename`: state kept, the name must be unique in its Source). Every press reads the Watch again: one that was removed or renamed meanwhile shows "This Watch no longer exists." with **⬅ Watches**. **Chats** opens the `/chats` report. In a chat that is not the Admin chat `/start` still starts the claim.

**Location and radius (Kleinanzeigen).** **Location** on the card asks for a city (reply to the prompt; **Nationwide** on it removes `location`, `location_id` and `radius_km` together, **Cancel** abandons it). The bot asks Kleinanzeigen for places through the running Source (the same lookup as `/add`, with the same back-off) and offers up to 8 of them as buttons, plus **Type again** and **Cancel**; nothing is chosen for you. Choosing one stores `location` (the chosen label) and `location_id` at once and keeps the current radius, seeds the Watch again silently and opens the card. Only a Watch that had no radius yet (it was nationwide) is asked for one, 5 / 10 / 20 / 30 / 50 / 100 / 150 / 200 km, and nothing is saved until one is pressed. **Radius** on the card (shown only when a location is set) opens those buttons with the current one marked ✅; a press changes only the radius. A city Kleinanzeigen does not know gives the error and a fresh prompt; a blocked or failed lookup gives the error and saves nothing (a block also puts the Source into its back-off).

**Categories (Kleinanzeigen).** **Categories ▸** on the card opens a screen listing the configured include and exclude ids with their names, each as a **❌** button that removes it (saved at once), plus **Browse**, **Add by id** and, while any id is set, **Clear all** (removes both lists and the empty `categories` block). **Browse** walks Kleinanzeigen's category tree: a level shows its subcategories as buttons (✅ marks an included, 🚫 an excluded one) and, for the category you are in, **Include** and **Exclude**; **⬅ Back** goes up a level. **Add by id** is a reply prompt for ids separated by commas, which are included. Every change is checked like any edit (an unknown id, an id both included and excluded, an exclude that leaves nothing are refused with the reason and nothing is saved) and seeds the Watch again silently. The tree is fetched from Kleinanzeigen through the running Source (same back-off) the first time it is needed and kept in memory until the watcher restarts; if the fetch fails, the screen shows the plain ids, **Browse** answers with the error and the fetch is tried again at the next press.

**Adding a Watch from the Menu.** **Add Watch** on Home (or `/add` with nothing after it) shows a button per Source. Pick one and reply to the prompts: the Watch's **name** (unique in that Source), then for Kleinanzeigen its **term**. The Watch is stored **paused** with only those fields (chat: default, nothing else set), the prompts and your replies are deleted, and its card opens fresh with "Added 'x'. Paused until you start it." An invalid answer (a name already used, an empty term, anything the Source's check refuses) saves nothing: you get the reason and the same prompt again, and **Cancel** on the prompt abandons it. A paused Watch that has never been seeded (no seen items recorded) shows **▶ Start** instead of **Resume**; it asks **Post current matches** or **Start silently** and resumes the Watch with `backfill` set to match (on, or removed), so its first run behaves as `/add` with or without `backfill` does. A paused Watch that has run before, or that waits for a silent re-seed after a change, keeps **Resume**. Everything else (location, filters, chat) is set afterwards from the card. `/add <source>` with YAML works as before and starts the Watch at once.

**Replying to prompts.** A field that needs text sends a prompt below the card naming the field and its current value, with an inline **Cancel** (and **Clear** for an optional field, which removes the key; an empty `match` or `price` block goes with it). Answer by *replying* to the prompt (swipe or tap Reply on it; whoever is in the Admin chat may): the value is checked like `/edit` does, saved and the Source told (a change to `term` seeds the Watch again silently, anything else does not); the bot then deletes the prompt, the old card and your reply (if it may) and sends the updated card fresh at the bottom with a one-line note. In a **private** Admin chat a plain message also answers the newest pending prompt, so losing the reply box does not matter; in a group only replies count and other talk is ignored. An invalid answer (a bad regex, a negative price, a name already used) saves nothing: you get the reason and a fresh prompt, and your invalid reply is deleted. Prompts are kept in memory only, expire after 1 hour and are gone after a restart; an expired prompt message is deleted at the next message or button press, and a reply to an expired one is deleted with the message it replied to and opens Home with "That prompt expired; open the field again from /menu." on top `/cancel` drops every pending prompt. |
| `/settings` / `/settings <source>` | Without anything after it, opens the **Settings** screen of `/menu` (**Settings** on Home): a button per Source that has settings (mydealz and Kleinanzeigen), then a card listing the Source's settings (mydealz: `interval`, `recheck_interval`, `expired_watch_days`; Kleinanzeigen: `interval`, `hearted_interval`, `max_pages`, `seed_pages`, `backoff_max`) with the value (`90 s`) or `— (default 3600 s)`. Press a setting and reply to the prompt with a number; **Clear** on the prompt removes the key (back to the default). A value is checked like at startup (below the minimum: the reason and a fresh prompt) and applies as the command does: "at its next cycle" for a running Source, "when it starts" otherwise. With a Source, shows the Source's settings (`mydealz`: `interval`, `recheck_interval`, `expired_watch_days`; `kleinanzeigen`: `interval`, `hearted_interval`, `max_pages`, `seed_pages`, `backoff_max`) as YAML. Send `/settings mydealz` followed by the complete new YAML (on the next lines) to change them; the same checks as at startup apply, and nothing changes when one fails. Keys you leave out go back to their default. |
| `/add <source>` | Without anything after it, `/add` opens the **Add Watch** buttons of `/menu` (see *Adding a Watch from the Menu*). With a Source, adds a Watch (`/add kleinanzeigen` or `/add mydealz`). Send the Watch as YAML on the lines below the command, or attach a `.yaml` file with `/add <source>` as its caption; the YAML is one entry of the config's `searches:` / `watches:` list. It is checked like at startup, including the network checks (Kleinanzeigen: the location lookup and the category ids, through the running Source, so a Source the site blocks refuses; Telegram: the bot's rights in a chat no Watch uses yet). Only if everything passes is it saved; the reply says what was found (e.g. `Leipzig → 4233 (Leipzig - Sachsen)`, `chat -100123 OK`) or why not, and then nothing has changed. Names are unique per Source. The Watch starts like a first run at the Source's next cycle: silent seeding, or the backfill if it has `backfill: true`. |
| `/edit` | Opens the Watches screen (as `/list`). |
| `/edit <name>` | Opens the Watch's card (**More ▸ › Edit as YAML** shows its YAML). Send `/edit <name>` followed by the complete changed YAML (or as an attached `.yaml` file) to save it; the same checks as `/add`. The name cannot be changed. `chat_id` may also be a channel or group `@username` (`chat_id: "@mychannel"`, quoted in YAML): it is resolved with Telegram when you save and stored as the number, so `/export` stays numeric; an unknown name, or a person's, is refused and nothing is saved. `/add` and `/import` accept it too. Changing the filters (`match`, `private_only`, `shipping`, `chat_id`, ...) applies to new items only. Changing what is fetched (Kleinanzeigen `term`, `location`, `location_id`, `radius_km`, `categories`) seeds the Watch again silently, like a first run; Hearted Posts are kept and still re-checked. If the name exists in both Sources: `/edit <source> <name>`. |
| `/rename <old> <new>` | Renames a Watch and moves all its state with it in one step (seen items, Posts and their Message map, hearts, forward records): Hearted Posts keep being re-checked and edited under the new name, a heart on an old Post reaches the renamed Watch, and nothing is posted again. The Watch keeps its place in `/list` and its paused state. Names with spaces go in double quotes (`/rename tv "big tv"`); if the name exists in both Sources: `/rename <source> <old> <new>`. Refused, changing nothing, when the new name is invalid or already used in that Source. While the Source runs, the rename happens between two cycles (never inside one) and a pending *Post current matches* (and its status message) follows the new name. |
| `/import` / `/import replace` | Imports Source sections from a YAML block under the command or an attached `.yaml` file, in the layout `/export` writes (and the old config used). A `telegram:` section is rejected: chat ids are not part of an import (the Admin chat and default chat are stored settings) and the bot token stays in the environment. Everything is validated first, with the parser and the same network checks as `/add` and `/edit` for each added or changed Watch (unchanged ones are not checked again); one error rejects the whole file and changes nothing. Then a summary per Source (`Kleinanzeigen: adds 2, changes 1, removes 0`, plus `settings changed`) comes with **Confirm** / **Cancel**; nothing changes before Confirm. *Merge* (`/import`): Watches matched by name are replaced (as `/edit`: a changed fetch key seeds that Watch again silently), new ones are added, others stay. *Replace* (`/import replace`): Watches of a Source in the file that the file lacks are removed with their state (as the Remove button: Hearted items stay followed; Posts stay in their chats). **`/import replace` removes Watches only within the Sources the file contains**: a Source section that is missing from the file is never touched, whatever it holds. In a file, `paused: true` / `paused: false` on a Watch pauses or resumes it (it is a flag of the file, not part of the Watch's config); without the key a stored Watch keeps its pause state, and a new Watch starts running. Settings are replaced only when the file's section lists some. A Source that is switched off keeps its switch: the changes are saved and apply when you switch it on; a Source not stored yet is created and starts. A file that changes nothing (an export imported again) says `changes 0` and has no buttons. The pending import is kept in memory, one at a time, with a token of its own: a newer `/import`, Cancel, a second press, a restart or 15 minutes make an old button answer "expired" and change nothing, and if what the import would do changed since the check (any Watch it touches differs from then), Confirm refuses. The whole import is written in one database transaction, so a failure part way changes nothing. |
| `/export` | Sends `watcher-config.yaml`: every Source section with its settings and Watches, in the config file layout. This is the **backup**: paste it into a config file (minus the `paused:` keys) or import it again unchanged; paused Watches carry `paused: true`. |
| `/addchat` | Step-by-step guide to add the bot to a channel (as administrator; deep link `https://t.me/<bot>?startchannel&admin=post_messages+edit_messages+delete_messages`) and to its linked discussion group (`https://t.me/<bot>?startgroup`). The [chat report](#chat-report) then follows automatically. If it does not, send the channel's or group's `@username` (the whole message) or forward one of its posts (for a private channel) to the Admin chat: the bot looks the chat up (`getChat`), checks it and sends the same report (an existing report is edited in place). An unknown username, or a person or bot, gets an explanation instead. |
| `/hearted` / `/hearted <chat id or title>` / `/hearted off` | The **Hearted chat**, one for all Sources. Without anything after it, opens the **Hearted chat** screen of the Settings (**Settings › Hearted chat**): the current choice, a button per Known chat that can be it, and **Unset**. With a Known chat's id or exact title, sets it; `off` unsets it. A chat that cannot be it is refused with the reason (see [Setting up the Hearted chat](#setting-up-the-hearted-chat)). Setting it copies every item already Hearted into it, one by one, and the Admin chat reply says how many; changing it leaves the copies in the former chat untouched (see **Hearted copy**). |
| `/chats` | Lists the Known chats, one message each: title, kind, rights status (what to fix when not usable), linked discussion group, the Watches that use it and whether it is the default chat or the Hearted chat. **[Set default]** (only for usable chats) makes it the default chat: Watches without `chat_id` post there from their next cycle. **[Forget]** forgets the chat (the bot stays in it); it is refused, naming the Watches, while a Watch (of any Source, switched off or not) , the default chat or the Hearted chat uses it. The default chat and the Hearted chat are stored settings and not part of `/export` or `/import`. |

The reply to `/add` (without `backfill`) and to `/edit` carries a **Post current matches** button. Pressing it makes the Watch's next cycle post the matches currently online that have no Post yet, through the normal send path (Kleinanzeigen: the pages a seeding reads; mydealz: page 1 of `/alles`, plus `/hot` when `min_temperature` is set). Items already posted are not posted again, and pressing it twice does not post twice. Pressing the button sends a **status message** in the Admin chat, which the Source edits in place as it works: `⏳ 'rad': waiting for the next cycle…`, then `reading result pages (2/5)…` (mydealz: no page total), `checking listings 14/52 · 3 posted` and finally `✅ 'rad': done — 52 checked, 5 posted.` A pass that stops early (the site blocks, a send fails, shutdown) says `⚠️ … interrupted after 14/52 · 3 posted (reason); it continues at the next cycle.` and goes on editing the same message at that next cycle. Pressing again leaves the newer status message as the one that counts and marks the older one `↪ superseded by a newer request below`. Edits are throttled to one per 3 seconds per message (a new phase and the end are shown at once); a deleted message or a failed edit is ignored. A Watch that is paused or whose Source is not running gets a plain reply instead. The request and its status message are kept in memory only, so a restart of the process before that cycle drops them.

Example:

```
/add kleinanzeigen
name: gravel
term: gravelbike
location: Leipzig
radius_km: 20
match:
  none: [defekt]
```

**Pause, resume, remove.** The buttons under a shown Watch. *Pause* stops polling it; its
Hearted Posts are still re-checked and edited (never deleted for no longer matching), hearts on its
Posts are still recorded, and its state (seen items, Message map) is kept. The paused flag is stored in the database, so it survives a restart. A Source whose
Watches are all paused keeps running while Hearted items are followed, else it stops until one is resumed. *Resume* continues where it stopped, without seeding
again: whatever appeared meanwhile is judged like any new item. `/export` writes a paused Watch with
`paused: true` and `/import` applies that flag, so a restore into a fresh database keeps it paused. *Remove* asks **Confirm** / **Cancel**; on Confirm the Watch and its
state (seen items, Message map, hearts, forward records) are deleted, so a later Watch of the same name
starts like a first run, except for its Hearted items: the confirmation names them ("3 Hearted items
stay followed") and they stay followed. Their records and Message map are kept, they are re-checked
every `hearted_interval` (Kleinanzeigen) or `recheck_interval` (mydealz) and their Posts edited when
they change, but never deleted for no longer matching. Un-heart a Post to stop following it. Its Posts stay in their chats untouched. If the Source is running, the removal
happens between two cycles (you get a message when it is done); a pending *Post current matches* or
re-seed of that Watch goes with it.

**Source on/off.** The Watches screen (`/list`) has per Source a *Switch off* / *Switch on* button. Switching off lets
the Source finish the cycle it is in and then stops its thread; the Watches and all state are kept.
Switching on starts it again, with the same checks as at startup (the Telegram setup of its chats,
then the Source's own preparation); if that fails, you get a message and the Source is switched off
again. A Source without Watches does not run until it has one. The watcher also runs with no Source
at all and then only answers the Admin chat.

**Changes apply live.** A changed setting or Watch list is picked up by the affected Source between
two cycles (never in the middle of one, never while it is sending); no restart is needed. Only
The bot token (environment) needs a restart.

If the config file still contains Source sections or `telegram:` chat ids that are ignored (they
live in the database since the first start imported them), the Admin chat gets one warning at
each start.

## Chat report

When the bot is added to a channel or group, or its status or rights there change, the Admin chat gets one report message for that chat (the bot listens for Telegram's `my_chat_member` updates). Later changes for the same chat **edit that message in place**; a new message appears only for a warning. Chats the bot was added to before there was an Admin chat are stored and reported right after the first claim. Private chats and the Admin chat itself are not reported. `/addchat` explains how to add the bot and how to ask for the same report by `@username` or a forwarded channel post.

| Line | Meaning |
| ---- | ------- |
| `Channel "News"` / `Group "Family"` | Kind and title of the chat. |
| `Bot: administrator` | The bot's status there (`administrator`, `member`, `left`, `kicked`). |
| `Post messages: yes/no` | Channel only: the right the bot needs to post. Required. |
| `Edit messages`, `Delete messages` | Channel only: needed to update and clean up Posts (hearts, expiry). Shown, with a hint when missing, but they do not block the chat. |
| `Send messages` | Group only: whether the bot may send. Required. |
| `Discussion group: "..."`, `Bot there: ...` | Channel only: the linked discussion group (comments mode) and the bot's status in it. The bot must be an administrator there. |
| `Not usable yet. To fix:` | A list of what is missing. It is the same check the watcher runs at startup. The report is edited as soon as the fix is made, also when the bot is added to the discussion group. Only **Ignore** is offered. |
| `Ready: the bot can post here.` | The checks pass. **Use as default chat** and **Remember** are offered. |
| `Can't be the Hearted chat yet. To fix:` | Only when the chat is ready but fails what the Hearted chat additionally needs: the delete right, or ❤ / 💩 not an allowed reaction. It names the reason. The chat stays usable as a default chat or for a Watch. |
| `This is the Hearted chat.` | The chat is the Hearted chat. |

**Use as default chat** stores the chat as the default: Watches without a `chat_id` post there (and not to the Admin chat). **Remember** keeps the chat in the list of known chats. **Ignore** is refused, naming the Watches or the default chat, while any uses the chat (like **Forget**); otherwise it asks **Confirm** / **Cancel**; on Confirm the bot leaves the chat and forgets it, Cancel changes nothing. Known chats (id, kind, title, linked group, last check result) are stored in the database. A chat the bot already posts to without ever having been reported (the default chat or a Watch's `chat_id` from `config.yaml`) is checked and reported once when the process starts, so `/chats` lists it too.

### Setting up the Hearted chat

The **Hearted chat** is one optional chat for all Sources, where Hearted items are kept together. Set it up like this:

1. Add the bot to a channel (or group) as for any Watch chat (`/addchat`), and make it an administrator with **Post messages**, **Edit messages** and **Delete messages**. Without the delete right the bot cannot remove the copy of an item that is no longer followed.
2. In the chat's settings under *Reactions*, allow **❤ and 💩** (allowing all reactions does it). The heart starts following an item, the 💩 stops it. A chat that restricts the reactions to others cannot be the Hearted chat.
3. In the Admin chat press **Settings › Hearted chat** (or send `/hearted`) and choose the chat. Only Known chats whose check passed and that meet the two points above are offered; the others are listed with the reason, and the chat's report says the same. **Unset** (or `/hearted off`) removes it again.
4. Keep the Hearted chat unmuted and mute the Watch chats instead: Telegram never notifies about an edit, so a Hearted item should arrive where a notification rings.

The chat can be neither forgotten nor ignored (the bot would leave) while it is the Hearted chat. If it is removed from the chat or loses a right there, the Admin chat is warned like for any chat in use. Telegram does not report a change of the allowed reactions, so one is noticed at the next check of the chat (send its `@username` here, or when its rights change).

If the bot is removed from a chat, or loses a needed right there, and a Watch or the default chat uses it, the Admin chat is warned at once, naming the Watches (a discussion group counts for the channel it belongs to). Nothing is paused automatically.

## How it behaves

- `watcher --once` dry-runs every configured Source, `watcher --once --source kleinanzeigen`
  just one (the name of its config section); nothing is sent and no state is written.
- Each search is polled about every 5 minutes (`kleinanzeigen.interval`, ±30% jitter), fetching page 1 sorted newest
  first; new listings are opened with a 2–5 s pause between requests. If the last listing of
  a page (ignoring sponsored ones) is not known yet, the next page is read too, up to 5 pages
  per poll (`kleinanzeigen.max_pages`), so a burst of new listings is not missed. After
  failures or blocks the wait doubles from 5 minutes up to `kleinanzeigen.backoff_max` (6 h).
  Hearted listings are re-checked on their own schedule, `kleinanzeigen.hearted_interval` (as
  `interval` when not set), whether or not their search is due, paused or removed.
  The first run of a search reads `kleinanzeigen.seed_pages` (3) pages. If 5 pages are read without reaching a
  known listing (a very broad term, e.g. with no location) a warning is logged and the
  listings beyond that are missed. The dry run (`--once`) reads page 1 only.
- You are notified at most once per listing per search, also across restarts.
- A matching listing arrives as an album of up to 10 photos (caption: title, price, location,
  link, and a `🎯 Treffer: …` line naming the Match rule terms that hit) followed by the full description. Listings without photos arrive as text.
- For a channel with a linked discussion group (see [posting to a channel with
  comments](#optional-posting-to-a-channel-with-the-description-as-comments)) the album (or, for
  a listing without photos, a header message) is posted to the channel. Telegram forwards the
  post into the discussion group automatically; the crawler waits for that forward (long
  polling `getUpdates` for up to about 60 s) and sends the description as replies to it, which
  puts it into the post's comment thread. If the forward does not show up in time, or the bot
  may not write in the discussion group (the log then says to add it as an admin), the listing
  stays un-notified and the next cycle only finds the forward and sends the missing description
  parts; the album is never posted twice. Other chats (private chats, groups) behave as before.
- **Keeping posts up to date:** react with a heart to a listing's post and the crawler
  re-fetches that listing every cycle (also when it has left the first results page). It edits
  the posted messages when the title, price, description or photos change (a changed photo is
  replaced in place; additional photos arrive after the description and are tracked too; photos
  added later are merged into the same post, see Known limitations). If
  the listing is deleted on Kleinanzeigen the post gets the prefix "❌ Nicht mehr verfügbar" and
  tracking stops. If it no longer matches the search (private sellers, keywords, price; the category
  rule does not apply to hearted listings) its messages are deleted, unless its Watch is paused
  or removed (then it is only edited); it stays
  watched and is posted again when it matches again. A heart belongs to the listing, not to one
  post: when two searches posted it, it is re-fetched once and every post of it is edited. Remove the
  heart to stop watching (in a group the listing stays watched until every user has removed their
  heart, and until no post of it carries one). This
  needs the bot to be an **administrator** of the channel or group (Telegram only delivers
  reactions to admins) and no webhook; reaction updates are read by the watcher's listener thread with `getUpdates` (see
  [Admin chat](#admin-chat)) and handed to the Source at the start of its next cycle. Posts made before this feature are not tracked. `--once` does none of this.
- Telegram posts to channels are sent at least 2 s apart (`TELEGRAM_MIN_GAP_S`); the Admin chat's own messages, edits and documents (the Menu and command replies) are not paced.
  Waiting for the forward (`getUpdates`) is not subject to this gap.
- If Kleinanzeigen blocks the crawler (HTTP 403/429, captcha) the search backs off
  exponentially. Blocks and suspected layout changes are reported to the admin chat at most
  once per hour.

Logs never contain the bot token: `httpx`/`httpcore` request logging is turned down to
WARNING, and any Telegram API URL that does reach a log line is redacted. Kleinanzeigen fetches
are logged by the crawler itself (URL only).

## Development

Requires [uv](https://docs.astral.sh/uv/getting-started/installation/).

```sh
uv sync                # workspace venv in .venv, including the dev group
uv run pytest          # Deprecation(Pending)Warnings fail the run (see pyproject.toml)
uv run mypy            # strict
```

The repo is a [uv](https://docs.astral.sh/uv/) workspace with five packages; the root
`pyproject.toml` holds the shared dev tooling config.

- `packages/watcher/` is the program: the `watcher` command, the config (`telegram:`; Source sections are
  imported once into the database, `watchstore.py`), the Source interface and the Orchestrator that runs one thread per
  Source and owns the one bot (all Telegram calls are serialised; channel posts are paced together).
- `packages/ka_crawler/` is the Kleinanzeigen Source (a library, no command of its own): search
  and listing parsing, matching, the cycle and the SQLite state of searches and listings. It turns a listing into a
  `Post` (`posting.py`) and hands it to tgpost.
- `packages/md_crawler/` is the mydealz Source (a library): it reads the Threads embedded in
  `/alles` (`ThreadMainListItemNormalizer` JSON), keeps its state tables (`md_*`) in the state
  database and turns a Thread into a `Post`. Tests use pages saved from the live site in
  `packages/md_crawler/tests/fixtures/`.
- `packages/watchconfig/` holds the Watch config both Sources share: `ConfigError`, chat id
  parsing, the validation helpers and the text match rule (`all` / `any` / `none` / `regex`, with
  `MatchRule.matches`). Sources depend on it, never on each other.
- `packages/tgpost/` holds all Telegram code and knows nothing about Kleinanzeigen: sending
  Posts (albums, text, comments mode), the Message map (which Telegram messages belong to which
  Post), heart reactions, edits, deletes, the per-Post send progress, and the startup check.
  Its tables (`posts`, `messages`, `heart_users`, `forwards`) share the state database; a
  heart is reported to the watcher through a callback, which is how Kleinanzeigen marks a listing
  as watched. `tgpost.testing` has the fake Bot API used by both packages' tests.

Tests drive `run_cycle` through `httpx.MockTransport` with real saved pages in
`packages/ka_crawler/tests/fixtures/` (`captcha.html` is hand-crafted and `listing_no_photos.derived.html` is
derived from a real page with its gallery removed; see the comments in the test setup).

## Known limitations

- Telegram refuses to delete old messages (48 h in private chats and basic groups) and in
  channels where the bot lacks the delete right. Such a message cannot be removed: the bot edits
  it to "❌ Passt nicht mehr zum Filter" (or "–" for a surplus description part) and stops
  tracking it, but it stays in the chat. When a listing's photos change, a slot is re-sent with
  `editMessageMedia`; photos beyond the album arrive after the description. If the description
  later grows, those extra photos are deleted and sent again after the new parts, so they stay
  last.
- Telegram cannot add a photo to an existing album. When new photos appear after the post, the
  last group of extra photos (fewer than 10) is deleted and sent again together with the new
  ones, so they stay one post; groups of 10 are never touched. If Telegram will not delete part
  of that group (48 h limit), the older messages stay as they are and only the newer photos are
  sent as one album, so very old separate photos are merged as far as possible. Old separate
  photos are not merged while no new photo arrives.

- Kleinanzeigen A/B-tests a different listing-page layout, served after a cookie is set.
  The client therefore never replays cookies. If the old layout disappears the parser will
  report a layout change to the admin chat.
- Re-evaluation of unmatched listings is triggered only by a change in the title/teaser shown
  on page 1 of the search results; the listing is then re-opened and re-matched if its
  title, description or price differ from last time. An edit deep in the description (beyond
  the teaser) is therefore noticed only once the title or teaser changes too.
- A notification that fails halfway (album sent, description not) is resumed on the next
  cycle: only the missing messages are sent.
