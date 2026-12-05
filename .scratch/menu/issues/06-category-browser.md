# 06: Category browser

**What to build:** Kleinanzeigen [Categories ▸]: the configured include and exclude ids with names, each with [❌]; [Browse] walks Kleinanzeigen's category tree (fetched as for validation, cached in memory for the process's life), each level listing subcategories as buttons and offering [Include] / [Exclude] for the current one; [Add by id] reply prompt (comma-separated, include). Validated as any edit (unknown id, overlap, exclude leaving nothing). Spec decision 12.

**Blocked by:** 04

**Status:** ready-for-agent

- [ ] Tests: browse down two levels and include; exclude; remove; add by id incl. unknown id refused; tree fetched once; fetch failure reported, nothing saved
- [ ] README: categories from the Menu
- [ ] No deprecated libraries or APIs
