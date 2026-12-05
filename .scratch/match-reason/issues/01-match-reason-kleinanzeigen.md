# 01: Match reason on Kleinanzeigen Posts

**What to build:** The first end-to-end slice of the spec (decisions 2–8, 10–12) on Kleinanzeigen. The Match rule can report what it hit in a text: the `all` terms, every `any` term and every distinct regex find, as in decision 3. It does this in `watchconfig`, so mydealz can reuse it. A Post can carry a Match reason line that `tgpost` puts after the link, on album slot 0 or the header. The line is shortened with `…`, or dropped, so the base caption is never cut (decision 7). Kleinanzeigen Posts carry `🎯 Treffer: …` for their Watch, and updates recompute it. `--once` prints it.

**Blocked by:** None (can start immediately)

**Status:** done

- [x] A listing hitting `all: [unbenutzt]`, `any: [OVP, originalverpackt]` (both present) and `regex: "\b(52|54) ?cm\b"` is posted with `🎯 Treffer: unbenutzt · OVP · originalverpackt · „54 cm"` as the caption's last line, after the link
- [x] Terms appear as configured, regex finds as found. Duplicates are dropped case-insensitively
- [x] A Watch without `all` / `any` / `regex` posts no Match reason line
- [x] A Post without photos has the line at the end of its header message
- [x] A caption near 1024 characters keeps title, price, location, link and markers whole. The line is shortened with `…` or dropped
- [x] A Hearted listing whose description now hits other terms gets its caption edited to the new line, and no Change notice is sent for that alone
- [x] `--once` prints the Match reason with each Kleinanzeigen match
- [x] Unit tests for the hit report in `watchconfig` (all / any / regex, case, duplicates, empty rule)
- [x] `DESIGN.md` "Telegram notification format" mentions the line
