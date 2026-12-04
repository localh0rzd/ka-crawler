# 01: Move ka-crawler into a uv workspace

**What to build:** Turn the repo into a uv workspace with `packages/ka_crawler` holding today's code and tests unchanged. No behaviour change, no new packages yet. Dockerfile, systemd unit, README and `pyproject.toml` follow the new paths. See spec "Implementation Decisions".

**Blocked by:** None (can start immediately)

**Status:** done

- [x] `packages/ka_crawler` with its own `pyproject.toml`; root `pyproject.toml` is the workspace
- [x] All existing tests, mypy strict and the deprecation-warning filters pass from the repo root
- [x] `ka-crawler --once` still works; Docker image builds
- [x] README: install, test and Docker build instructions match the workspace layout
- [x] No deprecated libraries or APIs
