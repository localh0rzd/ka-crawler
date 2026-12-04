# 06: Full description: matching and posting

**What to build:** Fetch the Thread page (`/share-deal/<id>`, following the redirect) and read the description from `window.__INITIAL_STATE__`. The `match` rule now runs over title plus full description. The page is fetched only for Threads that pass every rule that does not need the description, at most once per Thread per cycle, with polite delays. The description goes out as the Post's body: follow-up message, or comment thread in comments mode, as for Kleinanzeigen. Spec stories 14, 27, 30.

**Blocked by:** 05

**Status:** ready-for-agent

- [ ] Fixtures: Deal page, Voucher page; parser returns plain-text description (HTML converted, entities unescaped)
- [ ] Test: a Thread failing the price rule causes no Thread page request
- [ ] Test: comments mode puts the description in the discussion group
- [ ] README: `match` covers the full description; Posts carry the description (follow-up or comments mode)
- [ ] No deprecated libraries or APIs
