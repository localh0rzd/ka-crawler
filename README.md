# ka-crawler

Watches Kleinanzeigen searches around a city and sends a Telegram notification (photos, full
description, link) when a listing matches your filter. Design: `DESIGN.md`.

## Setup

```sh
python3 -m venv .venv
.venv/bin/pip install .            # Python >= 3.12
cp config.example.yaml config.yaml # edit searches and chat ids
export TELEGRAM_BOT_TOKEN=123456:ABC...
```

Create the bot with @BotFather and find your chat id by messaging the bot and calling
`getUpdates`. The bot token is only read from `TELEGRAM_BOT_TOKEN`, never from the config file.

```sh
# dry run: one cycle, prints matches, no Telegram calls, writes no state
.venv/bin/ka-crawler --once -c config.yaml
# run forever
.venv/bin/ka-crawler -c config.yaml --db state.db
```

Paths can also come from `KA_CRAWLER_CONFIG` / `KA_CRAWLER_DB`. Config changes need a restart.
The first run of a search silently marks the listings currently online as seen
(unless `backfill: true`).

## systemd (home server)

```sh
sudo useradd --system --home /opt/ka-crawler ka-crawler
sudo mkdir -p /opt/ka-crawler /etc/ka-crawler
sudo cp -r pyproject.toml src /opt/ka-crawler/ && cd /opt/ka-crawler
sudo python3 -m venv .venv && sudo .venv/bin/pip install .
sudo cp /path/to/config.yaml /etc/ka-crawler/config.yaml
echo 'TELEGRAM_BOT_TOKEN=123456:ABC...' | sudo tee /etc/ka-crawler/env
sudo chmod 600 /etc/ka-crawler/env
sudo cp deploy/ka-crawler.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now ka-crawler
journalctl -u ka-crawler -f      # one log line per search per cycle
```

State lives in `/var/lib/ka-crawler/state.db` (`StateDirectory=`). The unit uses `Restart=always`.

## Docker

```sh
cp config.example.yaml config.yaml                 # edit
echo 'TELEGRAM_BOT_TOKEN=123456:ABC...' > .env.ka-crawler
cp compose.example.yaml compose.yaml
docker compose up -d --build                       # config mounted read-only, state in a named volume
docker compose logs -f
docker compose run --rm ka-crawler --once          # dry run (no state written)
```

The image runs as a non-root user; `KA_CRAWLER_CONFIG=/config/config.yaml` and
`KA_CRAWLER_DB=/data/state.db` point at the mounts.

## Development

```sh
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
