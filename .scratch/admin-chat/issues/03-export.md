# 03: `/export`

**What to build:** `/export` in the Admin chat sends one YAML document (as a file) with every Source section, Source settings and Watches, in the old config layout, so it can be pasted into a config or imported again unchanged. Spec decision 6.

**Blocked by:** 02

**Status:** done

- [x] Round-trip test: export → parse with the config parser → equal Watches and settings
- [x] README: `/export` as the backup
- [x] No deprecated libraries or APIs
