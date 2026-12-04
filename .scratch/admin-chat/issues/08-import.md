# 08: `/import` and `/import replace`

**What to build:** Takes an attached YAML file or a YAML block in the export / old config layout (Source sections only; a `telegram:` section is rejected with a hint that chat ids stay in the file). Everything is validated first, network checks included, as in `/add`. Then a summary per Source ("Kleinanzeigen: adds 2, changes 1, removes 0"; settings changed) with Confirm / Cancel. Merge (`/import`): Watches matched by name are replaced (edit semantics of 05), new ones added, others untouched. Replace (`/import replace`): Watches missing from the file are removed (remove semantics of 06). Nothing changes before Confirm; any error changes nothing. Spec decision 6.

**Blocked by:** 03, 05, 06

**Status:** ready-for-agent

- [ ] Tests: merge and replace summaries and results; one invalid Watch rejects the whole import; Cancel and an expired/second press change nothing; export → import is a no-op ("changes 0")
- [ ] README: `/import`, `/import replace`
- [ ] No deprecated libraries or APIs
