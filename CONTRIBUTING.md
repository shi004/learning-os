# Contributing to LearningOS

Thank you for your interest in contributing to **LearningOS**!

LearningOS is designed around a deliberate architectural boundary:
- **Deterministic state, scheduling, FTS5 search, triage, linting, and Vault sync** live in the Python MCP core (`mcp-server/src/learning_core/`).
- **Pedagogical workflow, Socratic tutoring, and domain rules** live in modular Skill files (`mcp-server/skills/learning-coach/`).
- **Interactive offline UI** lives in `mcp-server/studio_ui/` and compiles into `mcp-server/src/learning_core/assets/studio.html`.

Please keep this separation intact when proposing changes.

## Development Setup

### Prerequisites
- Python **3.12** or **3.13** and [`uv`](https://docs.astral.sh/uv/)
- Node.js **20+** and `npm` (only needed if you modify `mcp-server/studio_ui/` or run browser UI tests)
- A local Chromium-based browser (only needed for `tests/test_studio_ui.mjs`)

### Install Dependencies

```bash
# Python environment
uv --directory mcp-server sync --frozen

# Frontend dependencies (only needed for Studio UI development)
npm --prefix mcp-server/studio_ui ci
```

> **Windows note**: If an MCP host is already running `learning-core-mcp.exe` from `.venv`, set `$env:UV_NO_SYNC = "true"` before running `uv run` so `uv` does not attempt to overwrite an in-use virtual environment.

## Running Checks Before Opening a PR

All automated tests use isolated temporary SQLite databases and Obsidian vaults—never touch live personal learning data.

```bash
# 1. Python unit & integration tests
uv --directory mcp-server run pytest -q

# 2. Real stdio MCP smoke test (default 25-tool antigravity profile)
uv --directory mcp-server run python scripts/smoke_stdio.py

# 3. Real stdio MCP smoke test (headless 18-tool profile)
LEARNING_HOST_PROFILE=headless uv --directory mcp-server run python scripts/smoke_stdio.py
```

If you modified anything under `mcp-server/studio_ui/`:

```bash
# Rebuild the offline single-file Studio bundle
node mcp-server/studio_ui/build.mjs

# Run browser UI regression tests (verifies zero external network requests)
node mcp-server/tests/test_studio_ui.mjs
```

## Contribution Guidelines

1. **Keep PRs focused**: Prefer small, self-contained PRs with tests covering the behavior you changed.
2. **Preserve zero-offline-leak invariants**: Learning Studio (`studio.html`) must remain 100% offline with zero external CDN requests.
3. **Never commit personal data or secrets**: Do not commit `data/`, `vault/`, Bilibili cookies, API keys, or hardcoded local paths.
4. **Keep Skill files modular**: `SKILL.md` stays concise; detailed workflows belong in `mcp-server/skills/learning-coach/references/`.
5. **Licensing**: By submitting a contribution, you agree that your work will be licensed under the repository's [GNU AGPL-3.0](LICENSE) license.
