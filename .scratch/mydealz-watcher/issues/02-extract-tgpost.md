# 02: Extract the Telegram code into `tgpost`

**What to build:** Move all Telegram code out of `ka_crawler` (`notifier.py`, `telegram_check.py`, the Message map and heart tables of `store.py`) into `packages/tgpost`, generalised from Kleinanzeigen listings to **Post** (photos, caption, body text, link) keyed by `(source, watch name, item id)`. `ka_crawler` builds Posts from listings and keeps its Kleinanzeigen-specific decisions (when to re-check, "no longer matching → delete, stay watched"). Existing Message map and heart rows migrate in place with `source = 'kleinanzeigen'`. Still one process per Source at this point: `ka-crawler` runs as before.

**Blocked by:** 01

**Status:** done

- [x] `tgpost` has no imports from `ka_crawler` and no Kleinanzeigen wording except what callers pass in (e.g. the ❌ marker texts are parameters)
- [x] Send, comments mode, edit, album merge, undeletable-message and heart tests live in `tgpost` and test Posts
- [x] Every ka-crawler behaviour test still passes (import path changes only)
- [x] An existing state file from the current version migrates in place; a test covers it
- [x] README: nothing user-facing changes; only developer notes on where the Telegram code lives, if the README has any
- [x] No deprecated libraries or APIs

## Comments

The install commands in the README now list `./packages/tgpost` before `./packages/ka_crawler`, because pip cannot resolve uv workspace sources.
