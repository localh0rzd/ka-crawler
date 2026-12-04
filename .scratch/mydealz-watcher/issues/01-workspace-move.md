# 01: Move ka-crawler into a uv workspace

**What to build:** Turn the repo into a uv workspace with `packages/ka_crawler` holding today's code and tests unchanged. No behaviour change, no new packages yet. Dockerfile, systemd unit, README and `pyproject.toml` follow the new paths. See spec "Implementation Decisions".

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] `packages/ka_crawler` with its own `pyproject.toml`; root `pyproject.toml` is the workspace
- [ ] All existing tests, mypy strict and the deprecation-warning filters pass from the repo root
- [ ] `ka-crawler --once` still works; Docker image builds
- [ ] No deprecated libraries or APIs
