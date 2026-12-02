# 08: Docker image and example docker compose

**What to build:** I can run the crawler as a container as an alternative to systemd. A Dockerfile builds a small image that runs the long-running crawler; an example docker compose file mounts the config file and a volume for the SQLite state, passes the bot token via environment / env file, and restarts the container automatically.

**Blocked by:** 07

**Status:** done

- [x] Dockerfile builds a slim Python 3.12 image, runs as a non-root user, entrypoint is the crawler in long-running mode
- [x] State database path and config path are configurable and point at mounted locations in the container
- [x] Example compose file: config bind mount (read-only), named volume for state, `TELEGRAM_BOT_TOKEN` via env file, `restart: unless-stopped`
- [x] `--once` dry run can be invoked via the container (e.g. `docker compose run`)
- [x] Image builds and the container starts and logs a cycle (manual check)
- [x] README section on running with Docker
