# 05: Rich Telegram notification

**What to build:** A match arrives in Telegram as an album of up to 10 listing photos with a caption (title, price, location, link), followed by the full description as separate message(s). The crawler downloads the photos itself and uploads them. Long descriptions are split so nothing is cut off; captions are trimmed to fit. A listing without photos falls back to a text-only message. Telegram rate limiting is respected.

**Blocked by:** 02

**Status:** done

- [x] Matching listing with photos → one `sendMediaGroup` with ≤10 uploaded photos, caption on first item ≤1024 chars containing title, price, location, link; then `sendMessage` with the description
- [x] Description > 4096 chars split into multiple messages in order, nothing lost
- [x] Listing without photos → text-only message with header + description
- [x] Photo downloads use the OS temp dir and are cleaned up
- [x] Telegram 429 with `retry_after` → waits (via injected sleep) and retries
- [x] Any send failure leaves the listing un-notified for retry next cycle
