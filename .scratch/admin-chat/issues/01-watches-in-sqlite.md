# 01: Watches and Source settings live in SQLite, imported once from YAML

**What to build:** The Watches of every Source (Kleinanzeigen `searches:`, mydealz `watches:`) and the Source settings (on/off; mydealz `interval`, `recheck_interval`, `expired_watch_days`) are stored in the state file and read from there at startup. On a start where the database has no Watches and no Source settings yet, the YAML Source sections are validated with the existing parsers and imported in one transaction. On later starts, YAML Source sections are ignored and each start logs a warning that names them. `config.yaml` may now hold only `telegram:`, and "no Source configured" is no longer an error at parse time. `--once` reads Watches from the database read-only, or from YAML when the database is empty or missing. No chat features yet: the behaviour of a running process is unchanged. Spec decision 2; ADR 0002.

**Blocked by:** none

**Status:** done

- [x] Stored form: the same YAML/mapping shape a Watch has in the config, so the same parser validates config, database and later chat input (one parse path, one set of `ConfigError` messages)
- [x] Migration in place for existing state files; existing seen items, Posts and hearts keep working under the same Watch names
- [x] Tests: first start imports; second start ignores YAML and warns; invalid YAML on first start is a config error and imports nothing; `--once` with and without a database
- [x] `config.example.yaml` and README: Source sections are "imported once into the database"; back up the state volume
- [x] No deprecated libraries or APIs
