# AGENTS.md

Working agreements for coding agents in this repository.

## Project

Local-first MCP demonstrator for secure access to **synthetic** clinical research data.
Read `README.md`, `docs/architecture.md` and `docs/roadmap.md` before changing code.

## Hard rules

- Never introduce real patient data; all data is synthetic and seeded.
- Runtime stays local: no cloud model providers, no telemetry, no outbound calls.
- The model never authorizes anything; access control is deterministic and in code.
- No arbitrary model-generated SQL, no shell tools, no model-controlled paths.
- No medical advice or diagnostic functionality.
- Do not claim clinical validation, GDPR compliance or production readiness.
- Add dependencies only when a milestone uses them; pin them in `uv.lock`.
- Do not push or publish without explicit approval.

## Workflow

- Python 3.12+, `uv` for environment and lockfile, `pytest` for tests, `ruff` for lint and
  format.
- Keep the `src/` layout; no new abstraction layers without a milestone that needs them.
- Work one milestone at a time; stop at the current milestone's boundary.

## Verification

The M1 data pipeline is exercised by:

```bash
uv run python -m clinical_data_mcp generate
uv run python -m clinical_data_mcp build
uv run python -m clinical_data_mcp report
```


```bash
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

All four must pass before a change is reported as done.
