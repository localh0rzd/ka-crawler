# 05: `/add` and `/edit` with full validation

**What to build:** `/add <source>` takes a Watch as a YAML block or attached `.yaml` file in the format of one config list entry; `/edit <name>` first replies with the current YAML, then takes the changed version. Validation is the startup validation: parser `ConfigError`s, and the network checks that apply (Kleinanzeigen location lookup, category ids against the tree, Telegram rights check for a chat not yet in use). The change is saved only if all pass; the reply states the result (e.g. `Leipzig → 4233 (Leipzig - Sachsen)`, chat OK) or the error. Names are unique per Source; an edit cannot change the name. A new Watch starts like a first run (silent seeding, or `backfill`). Edit semantics: filter changes apply to new items only; a change to what is fetched (Kleinanzeigen `term`, `location`, `location_id`, `radius_km`, `categories`) re-seeds the Watch silently; Hearted Posts are re-checked against the new rule as usual. Spec decisions 4, 5 and 8.

**Blocked by:** 04

**Status:** ready-for-agent

- [ ] Tests: invalid YAML and each network check failing leave the database unchanged; add takes effect next cycle; fetch change re-seeds without posting; filter change does not re-judge seen items; name change in `/edit` rejected; duplicate name rejected
- [ ] Location lookup and category tree requests go through the Kleinanzeigen Source's client and back-off (a blocked Source rejects the change with a clear message)
- [ ] README: `/add` and `/edit` with an example
- [ ] No deprecated libraries or APIs
