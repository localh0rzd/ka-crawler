# watcher

`watcher` watches deal sites and sends you a Telegram message (photos, full description, link)
as soon as something matches your filter. Two Sources today: **Kleinanzeigen** searches and new
Threads on **mydealz.de**. One bot, one state file, managed from a Telegram chat.

Run it on an always-on machine at home (home server, Raspberry Pi, NAS): home IPs are much less
likely to be blocked by Kleinanzeigen than VPS/datacenter IPs.

More detail: [`DESIGN.md`](DESIGN.md) explains how it behaves, `/help` in the Admin chat lists
the commands.

## Quick try (Docker, nothing kept)

Needs a bot token (step 1); the state vanishes with the container. Send the logged `/claim`
code to the bot, then `/add` a Watch (step 3).

```sh
docker build -t watcher:try .
docker run --rm -it -e TELEGRAM_BOT_TOKEN='123456789:AA...' watcher:try
```

## 1. Create a bot and claim the Admin chat

1. Message [@BotFather](https://t.me/BotFather), send `/newbot`, and keep the **bot token**
   (`123456789:AA...`) secret. The token is only ever read from `TELEGRAM_BOT_TOKEN`.
2. Start the watcher (see below). With no Admin chat yet, it logs a one-time setup code:

   ```
   WARNING Setup: send /claim 7F3K-92QD to @your_bot in the chat that should become the Admin chat
   ```

3. Send `/claim 7F3K-92QD` to the bot in a private chat (or in a group:
   `/claim@your_bot 7F3K-92QD`). That chat is now the **Admin chat**: it takes commands and gets
   warnings (site blocks, layout changes, crashes). Anyone in it can change things.

The code is valid once, for one hour. **Lost the Admin chat, or want to move it?** Write
`/start` to the bot from the new chat, then `/claim` the fresh code from the log there.

## 2. Install

### Option A: Docker Compose

```sh
cp compose.example.yaml compose.yaml
echo 'TELEGRAM_BOT_TOKEN=123456789:AA...' > .env.watcher
chmod 600 .env.watcher
docker compose run --rm --build watcher --once   # dry run of the stored Watches
docker compose up -d --build
docker compose logs -f
```

State (including your Watches) lives in the `watcher-state` volume: **back it up**.

### Option B: Python + systemd

Needs Python 3.12+ with `venv`.

```sh
PKGS="./packages/tgpost ./packages/watchconfig ./packages/ka_crawler ./packages/md_crawler ./packages/watcher"
python3 -m venv .venv && .venv/bin/pip install $PKGS
export TELEGRAM_BOT_TOKEN='123456789:AA...'
.venv/bin/watcher --db state.db          # foreground, Ctrl+C to stop
.venv/bin/watcher --db state.db --once   # dry run of the stored Watches
```

As a service (from the repository root):

```sh
sudo useradd --system --home-dir /opt/watcher --shell /usr/sbin/nologin watcher
sudo mkdir -p /opt/watcher /etc/watcher
sudo python3 -m venv /opt/watcher/.venv
sudo /opt/watcher/.venv/bin/pip install $PKGS
echo 'TELEGRAM_BOT_TOKEN=123456789:AA...' | sudo tee /etc/watcher/env > /dev/null
sudo chmod 600 /etc/watcher/env
sudo cp deploy/watcher.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now watcher
journalctl -u watcher -f
```

State lives in `/var/lib/watcher/state.db`: back it up. Update: `git pull`, `pip install`, restart.

## 3. Add Watches

Send `/menu` in the Admin chat and press **Add Watch**, or send one as YAML:

```
/add kleinanzeigen
name: gravel
term: gravelbike
location: Leipzig
radius_km: 20
match:
  none: [defekt]
```

A new Watch first records what is already online silently, so you only get items that appear
afterwards (set `backfill: true`, or press **Post current matches**, to get the current ones too).

Filters both Sources share (all optional, case-insensitive, on title and full description searched separately):

```yaml
match:
  all: ["unbenutzt"]               # every term must appear
  any: ["OVP", "originalverpackt"] # at least one must appear
  none: ["defekt", "bastler"]      # reject if any appears
  regex: '\b(52|54) ?cm\b'
  in: {all: title, none: either}   # where each matcher looks (optional, per matcher)
  price: {min: 50, max: 300}       # items without a price pass
```

`in` takes `all` / `any` / `none` / `regex`, each one of `title`, `description`, `both` (must appear
in each) or `either` (the default, title or description): `all: title` needs every term in the
title, `none: title` rejects only a term in the title.

### The menu

`/menu` opens one live message; every screen ends with [⬅ Back] [↩ Card] [🏠 Menu].

| Screen | Buttons |
| ------ | ------- |
| Home | Watches, Add Watch, Chats, Settings |
| Watch card | Pause / Resume / ▶ Start, Post current matches, Name, Chat, toggles (Private only, Price required, Backfill, Free only, Exclude local), Shipping and Ad type (each cycles), Types, Match ▸ (All / Any / None, Regex, Price min / max, and for each matcher where it looks: All in / Any in / None in / Regex in, each cycles), Location and Radius, Categories ▸ (Browse, Add by id), Groups ▸ and Merchants ▸, Min temperature, More ▸ (Edit as YAML, Remove) |
| Settings | per-Source intervals and limits, Hearted chat |
| Chats | Set default, Forget (one message per chat below Home; the next list, Menu message or screen replaces them) |

YAML keys of a Watch (`match` as above; all but `name` and `term` optional):

- kleinanzeigen: `name`, `term`, `location`, `location_id`, `radius_km`, `chat_id`, `private_only`, `price_required`, `shipping`, `ad_type` (`any` default, `offer` = Angebote, `seek` = Gesuche), `backfill`, `match`, `categories: {include, exclude}`
- mydealz: `name`, `chat_id`, `match`, `backfill`, `min_temperature`, `groups`, `merchants` (each `{include, exclude}`), `types`, `free_only`, `exclude_local`
- `/settings`: kleinanzeigen `interval`, `hearted_interval`, `max_pages`, `seed_pages`, `backoff_max`; mydealz `interval`, `recheck_interval`, `expired_watch_days`

Leave `location` and `radius_km` out for all of Germany. Use `/export` for a backup of
everything and `/import` to restore it.

### Admin chat commands

| Command | What it does |
| ------- | ------------ |
| `/menu` | Buttons for everything: Watches, Add Watch, Chats, Settings. Edit a Watch from its card. |
| `/list` | All Watches; pause, resume, remove, switch a Source off or on. |
| `/add <source>` | Add a Watch from YAML (or an attached `.yaml` file). |
| `/edit <name>` | Show or replace a Watch's YAML. |
| `/rename <old> <new>` | Rename a Watch, keeping its state. |
| `/settings <source>` | Poll intervals and similar Source settings. |
| `/export`, `/import` | Back up / restore all Watches and settings as YAML. |
| `/addchat`, `/chats` | Add the bot to a channel or group; list known chats, set the default chat. |
| `/hearted` | Choose the Hearted chat (see below). |
| `/cancel`, `/help` | Cancel pending prompts; list commands. |

## Posting to a channel

1. Create a channel and (optionally) link a discussion group to it.
2. Add the bot as **administrator** to the channel (Post, Edit, Delete messages) and to the
   discussion group. `/addchat` walks you through it and reports what is missing.
3. Make it the default chat in `/chats`, or set a Watch's `chat_id`.

With a discussion group, the photos are the channel post and the description goes into its
comments. The bot must not have a webhook set (it uses `getUpdates`). The watcher checks the
Telegram setup at startup and exits with a clear message if something is wrong.

## Hearts: following an item

React with **❤** to a Post (the bot must be admin of the chat to see reactions) and the item is
re-checked regularly: the Post is edited when the title, price, photos or description change,
and a reply notifies you of price changes, reservations, expiry and removal.

**Buttons.** Right before each Post (not before a Hearted copy) the bot sends a small message
with the offer's title and two buttons; it is the one message of the Post that notifies, so
the notification names the offer (the Post itself follows silently). The buttons are there so one tap does what a reaction does, at once (channel reactions
reach the bot minutes late): **🗑 Löschen** deletes the Post like a 💩 (the Watch never posts
the item again), **❤ Merken** hearts the Post and then reads **❤ Gemerkt**; tapping again stops
following (a ❤ reaction still on a channel post does not heart it again until you remove it).
Only members of the Admin chat may use the buttons; anyone else sees "Nicht erlaubt". The
button message is deleted with its Post. For a channel with a discussion group, Telegram
forwards it there too: the bot deletes that forward, so it must be allowed to delete messages
in the discussion group. Posts sent before this feature have no buttons; the reactions still
work everywhere.

**Hearted chat** (optional): one chat that collects every Hearted item. Hearting a Post copies
the item there and follows the copy; put **💩** on the copy to stop following it.
Put **💩** on a Post itself to dismiss it: the Post (with its description comments) is deleted
and that Watch never posts the item again; other Watches' Posts of it stay. The chat needs
the bot as admin with Post, Edit and Delete rights, and ❤ and 💩 as allowed reactions. Set it
with `/hearted`. Keep it unmuted and mute the Watch chats: Telegram does not notify on edits.

## How it behaves

- Kleinanzeigen is polled about every 5 minutes, mydealz every 2; changes made in the Admin
  chat apply from the next poll, no restart needed.
- You are notified once per item per Watch, also across restarts.
- When a site blocks requests (HTTP 403/429, captcha) the Source backs off exponentially up to
  6 h and warns the Admin chat (at most once per hour).
- `watcher --once [--source mydealz]` is a dry run of the stored Watches: prints matches, sends nothing.

## Known limitations

- Telegram will not delete messages older than 48 h in private chats and basic groups; such a
  message is edited to say it no longer matches instead.
- Telegram cannot add photos to an existing album, so photos added to a listing later arrive as
  a separate album.
- An edit deep in a Kleinanzeigen description is only noticed once the title or teaser changes.
- Very broad searches can produce more new items per poll than `max_pages` holds; the older
  ones are then missed (with a warning in the log).

## Development

Requires [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run pytest     # deprecation warnings fail the run
uv run mypy       # strict
```

The repo is a uv workspace: `packages/watcher/` (the command, Admin chat, Orchestrator),
`ka_crawler/` and `md_crawler/` (the Sources), `watchconfig/` (shared Watch config and match
rules) and `tgpost/` (all Telegram code, plus the fake Bot API in `tgpost.testing`). Tests run
against real pages saved in each package's `tests/fixtures/`. Decisions: [`docs/adr/`](docs/adr/).
