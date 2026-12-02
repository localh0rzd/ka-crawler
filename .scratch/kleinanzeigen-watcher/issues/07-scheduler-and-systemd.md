# 07: Long-running scheduler and systemd deployment

**What to build:** The crawler runs indefinitely as one process. Each search is polled about every 5 minutes with ±30% jitter, with 2–5 s random pauses between requests; searches in backoff are skipped until due. An unexpected error in one search is logged and doesn't stop the process or other searches. Each cycle logs search name, listings seen, matches and errors. A systemd unit with `Restart=always` and setup notes let me run it on a home server.

**Blocked by:** 02, 06

**Status:** done

- [x] Default mode runs forever; per-search next-due times with ±30% jitter (verified with fake clock)
- [x] 2–5 s randomized delay between consecutive requests to Kleinanzeigen
- [x] Searches in backoff are skipped until their backoff expires
- [x] Unhandled exception in one search is logged; loop continues
- [x] Readable per-cycle log lines
- [x] Example systemd unit (env file for the bot token, `Restart=always`) and README setup notes
