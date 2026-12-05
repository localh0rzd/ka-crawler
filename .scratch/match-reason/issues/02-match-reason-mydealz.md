# 02: Match reason on mydealz Posts

**What to build:** Use the Match rule's hit report from 01 for mydealz Posts. The text is the Thread's title plus its full description, the same text `match_rule_passes` reads. The Post gets the same `🎯 Treffer: …` line after the link, and it is recomputed when a Thread's Post is updated. Only the Match rule's `all` / `any` / `regex` count. mydealz's list rules (price, Temperature, groups, merchants, free_only, ...) are not part of it (spec decision 2).

**Blocked by:** 01

**Status:** done

- [x] A Thread matching a Watch with `any` / `regex` terms is posted with the Match reason line after the link
- [x] A Watch with only list rules (empty Match rule) posts no line
- [x] The Expired marker and the Match reason sit together in a caption near the limit without cutting the base caption
- [x] A re-checked Thread whose description changed gets the recomputed line edited in
- [x] `--once --source mydealz` prints the Match reason with each match
