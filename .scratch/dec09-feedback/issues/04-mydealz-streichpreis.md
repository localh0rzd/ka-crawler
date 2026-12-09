# 04: mydealz: Streichpreis struck through in the Post

**What to build:** The mydealz Post caption shows the Thread's Streichpreis (`nextBestPrice`; 0 or missing = none) struck through after the price: `19,99 € ~~29,99 €~~ -33 %` (was `19,99 € (vorher 29,99 €, -33 %)`). tgpost gets a general formatting mechanism: `strike()` next to `bold()`, `STRIKE_START/END` markers, and `entities()` producing `bold` and `strikethrough` entities with UTF-16 offsets, applied by the Poster to every text, caption and media caption it sends or edits. Change notices stay unformatted.

**Status:** done

- [x] Tests: entities with strike, mixed/nested bold+strike, emoji (UTF-16) offsets; `price_line` / `build_post`; Poster send and edit with a `strikethrough` caption entity; md cycle caption
- [x] Fixtures checked: `nextBestPrice` is the old price (`displayNextBestPrice` is its text); 0 on vouchers means none
- [x] Kleinanzeigen unaffected (bold Match reason still works)
- [x] DESIGN.md, tgpost and md_crawler CONTEXT.md updated
- [x] No deprecated libraries or APIs
