# 04: mydealz tracer bullet: `/alles` page 1 to a Post

**What to build:** `packages/md_crawler` as a Source. Each cycle (default every 2 min ±20 %) fetch `/alles` page 1, parse the Threads from the embedded `ThreadMainListItemNormalizer` JSON, store them, and for each new Thread and each Watch with only a `match` rule over the title (description comes in 06), post the main image with a caption (title, price with old price/discount, shipping, merchant, temperature, group, voucher code, link). Text-only Post without image. First start records silently unless `backfill: true`. Config: `mydealz: {interval, watches: [{name, chat_id, match, backfill}]}`. Spec stories 13, 14 (title only), 22–24, 29, 31.

**Blocked by:** 03

**Status:** ready-for-agent

- [ ] Fixtures saved from the live site: `/alles`, a Thread without image
- [ ] Parser seam: page → Threads with every field listed in the spec's facts table; an image URL built from `mainImage` and checked live
- [ ] Primary-seam test: one cycle with `httpx.MockTransport` and a fake Telegram posts one Post per matching (Thread, Watch), none for known Threads, none on a silent first start
- [ ] `watcher --once --source mydealz` prints matches against the live site
- [ ] README and `config.example.yaml`: a `mydealz:` section with `interval`, a Watch with `match` (title only for now), `chat_id` and `backfill`
- [ ] No deprecated libraries or APIs
