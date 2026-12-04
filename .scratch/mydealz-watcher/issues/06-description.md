# 06: Full description: matching and posting

**What to build:** Fetch the Thread page (`/share-deal/<id>`, following the redirect) and read the description from `window.__INITIAL_STATE__`. The `match` rule now runs over title plus full description. The page is fetched only for Threads that pass every rule that does not need the description, at most once per Thread per cycle, with polite delays. The description goes out as the Post's body: follow-up message, or comment thread in comments mode, as for Kleinanzeigen. Spec stories 14, 27, 30.

**Blocked by:** 05

**Status:** done

- [x] Fixtures: Deal page, Voucher page; parser returns plain-text description (HTML converted, entities unescaped)
- [x] Test: a Thread failing the price rule causes no Thread page request
- [x] Test: comments mode puts the description in the discussion group
- [x] README: `match` covers the full description; Posts carry the description (follow-up or comments mode)
- [x] No deprecated libraries or APIs

## Comments

- Description location (live pages 2889135 Deal, 2889141 Voucher, 2026-12-04): `window.__INITIAL_STATE__.threadDetail.threadDetails.preparedHtmlDescription` (HTML with `<br />`, link buttons). `metaDescription` is a truncated teaser, not used.
- Fixtures `thread_deal.html` / `thread_voucher.html` are the untrimmed pages (about 50 KB each).
- Fetch rule: a Watch that seeds silently never fetches (records whether the list rules passed); a Thread failing a list rule for a Watch never fetches; otherwise one fetch per Thread per cycle (cached across Watches), also when the Watch has no `match` rule because the Post needs the body. `--once` dry runs fetch too, to evaluate `match`.
- Delay: 2-5 s (same range as Kleinanzeigen) before every Thread page request, via the injected `sleep`.
- Failure: never posted without description and not recorded, so retried next cycle. Block (403/429/challenge) stops further Thread page requests that cycle, sets `retry_after` with the same exponential back-off (counted on top of earlier blocks) and warns the admin. A 200 page without the state is a layout change (hourly admin warning, own kind); other HTTP errors are reported only. A Thread that stays 404 is retried each cycle while it remains on `/alles`.
