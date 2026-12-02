# ka-crawler

Watches Kleinanzeigen searches around a city and sends you a Telegram message (photos, full
description, link) as soon as a new listing matches your filter. Design: `DESIGN.md`.

Run it on an always-on machine at home (home server, Raspberry Pi, NAS). Home IP addresses are
much less likely to be blocked by Kleinanzeigen than VPS/datacenter IPs.

There are two ways to run it:

- [With Docker Compose](#option-a-docker-compose): easiest, only Docker is needed.
- [Without Docker](#option-b-without-docker-python--systemd): Python 3.12+ in a virtualenv,
  optionally as a systemd service.

Both need the same two preparation steps first.

## 1. Create a Telegram bot and find your chat id

1. In Telegram, message [@BotFather](https://t.me/BotFather), send `/newbot` and follow the
   prompts. You get a **bot token** like `123456789:AA...`. Keep it secret.
2. Open a chat with your new bot and send it any message (e.g. `hi`). Bots cannot message you
   before you have written to them.
3. Find your **chat id**:

   ```sh
   curl -s "https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates"
   ```

   Look for `"chat":{"id":123456789,...}` in the output. For a group, add the bot to the group,
   post a message there and use the group's (negative) id.

The token is only ever read from the `TELEGRAM_BOT_TOKEN` environment variable, never from the
config file.

## 2. Write the config

```sh
cp config.example.yaml config.yaml
```

Edit `config.yaml`: put your chat id into `telegram.default_chat_id` and
`telegram.admin_chat_id` (the admin chat gets warnings when the crawler is blocked or the site
layout changes, at most once per hour), and define your searches:

```yaml
searches:
  - name: rennrad-leipzig      # used in logs and state
    term: rennrad
    location: Leipzig          # resolved at startup; check the log line "Leipzig → 4233 (...)"
    # location_id: 4233        # optional: force a specific location if the name is ambiguous
    radius_km: 10              # one of 5/10/20/30/50/100/150/200
    private_only: false        # true: skip commercial sellers
    backfill: false            # true: on the first run, also notify about matches already online
    match:                     # every part optional; case-insensitive; title + full description
      all: ["unbenutzt"]       # every term must appear
      any: ["OVP", "originalverpackt"]   # at least one must appear
      none: ["defekt", "bastler"]        # reject if any appears
      regex: '\b(52|54) ?cm\b'
      price: {min: 50, max: 300}         # listings without a numeric price ("VB", "Zu verschenken") pass
```

See `config.example.yaml` for all options. Invalid values (unknown city, bad radius, broken
regex, missing fields or token) stop the program at startup with a clear error. Config changes
take effect after a restart.

**First run:** a new search silently marks all listings currently online as seen, so you are
not flooded. You only get messages for listings that appear afterwards, unless the search has
`backfill: true`.

## Option A: Docker Compose

Requirements: Docker with the Compose plugin (`docker compose version`).

```sh
cp compose.example.yaml compose.yaml
echo 'TELEGRAM_BOT_TOKEN=123456789:AA...' > .env.ka-crawler
chmod 600 .env.ka-crawler
```

`compose.yaml` mounts `./config.yaml` read-only, keeps the SQLite state in the named volume
`ka-crawler-state`, reads the token from `.env.ka-crawler` and restarts the container
automatically (`restart: unless-stopped`), including after a reboot.

Try your filters first with a dry run. It runs one cycle against the live site and prints the
matches instead of sending them (no Telegram calls, no state written):

```sh
docker compose run --rm --build ka-crawler --once
```

Then start it for real:

```sh
docker compose up -d --build
docker compose logs -f        # one summary line per search per cycle
```

Common operations:

```sh
docker compose restart                 # after editing config.yaml
docker compose up -d --build           # after updating the code (git pull)
docker compose down                    # stop (state volume is kept)
docker compose down -v                 # stop and forget all seen listings
```

The image runs as a non-root user. Inside the container `KA_CRAWLER_CONFIG=/config/config.yaml`
and `KA_CRAWLER_DB=/data/state.db` point at the mounts.

## Option B: Without Docker (Python + systemd)

Requirements: Python 3.12 or newer with `venv`
(on Debian/Ubuntu/Raspberry Pi OS: `sudo apt install python3 python3-venv`).

### Try it from the checkout

```sh
python3 -m venv .venv
.venv/bin/pip install .
export TELEGRAM_BOT_TOKEN='123456789:AA...'

# dry run: one cycle, prints matches, no Telegram calls, writes no state
.venv/bin/ka-crawler --once -c config.yaml

# run in the foreground until Ctrl+C
.venv/bin/ka-crawler -c config.yaml --db state.db
```

Paths can also be set via `KA_CRAWLER_CONFIG` and `KA_CRAWLER_DB`.

### Install as a systemd service

Run from the repository root:

```sh
sudo useradd --system --home-dir /opt/ka-crawler --shell /usr/sbin/nologin ka-crawler
sudo mkdir -p /opt/ka-crawler /etc/ka-crawler
sudo cp -r pyproject.toml src /opt/ka-crawler/
sudo python3 -m venv /opt/ka-crawler/.venv
sudo /opt/ka-crawler/.venv/bin/pip install /opt/ka-crawler

sudo cp config.yaml /etc/ka-crawler/config.yaml
echo 'TELEGRAM_BOT_TOKEN=123456789:AA...' | sudo tee /etc/ka-crawler/env > /dev/null
sudo chmod 600 /etc/ka-crawler/env

sudo cp deploy/ka-crawler.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ka-crawler
```

The unit runs as user `ka-crawler`, restarts automatically (`Restart=always`) and keeps its
state in `/var/lib/ka-crawler/state.db` (`StateDirectory=`).

Common operations:

```sh
journalctl -u ka-crawler -f                       # follow the logs
sudo systemctl restart ka-crawler                 # after editing /etc/ka-crawler/config.yaml
sudo systemctl stop ka-crawler                    # stop
```

To update: copy the new `pyproject.toml` and `src` to `/opt/ka-crawler/`, run
`sudo /opt/ka-crawler/.venv/bin/pip install /opt/ka-crawler` again and restart the service.

## How it behaves

- Each search is polled about every 5 minutes (±30% jitter), fetching page 1 sorted newest
  first; new listings are opened with a 2–5 s pause between requests.
- You are notified at most once per listing per search, also across restarts.
- A matching listing arrives as an album of up to 10 photos (caption: title, price, location,
  link) followed by the full description. Listings without photos arrive as text.
- Telegram messages are sent at least 2 s apart (`TELEGRAM_MIN_GAP_S`).
- If Kleinanzeigen blocks the crawler (HTTP 403/429, captcha) the search backs off
  exponentially. Blocks and suspected layout changes are reported to the admin chat at most
  once per hour.

## Development

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest -W error::DeprecationWarning -W error::PendingDeprecationWarning
.venv/bin/mypy src
```

Tests drive `run_cycle` through `httpx.MockTransport` with real saved pages in
`tests/fixtures/` (`captcha.html` is hand-crafted and `listing_no_photos.derived.html` is
derived from a real page with its gallery removed; see the comments in the test setup).

## Known limitations

- Kleinanzeigen A/B-tests a different listing-page layout, served after a cookie is set.
  The client therefore never replays cookies. If the old layout disappears the parser will
  report a layout change to the admin chat.
- Re-evaluation of unmatched listings is triggered only by a change in the title/teaser shown
  on page 1 of the search results; the listing is then re-opened and re-matched if its
  title, description or price differ from last time. An edit deep in the description (beyond
  the teaser) is therefore noticed only once the title or teaser changes too.
- A notification that fails halfway (album sent, description not) is resumed on the next
  cycle: only the missing messages are sent.
