# ClinicalDataMCP

Local-first MCP demonstrator for secure access to **synthetic** clinical research data.

The project is a portfolio artifact for medical data science work: it shows a normalized
clinical SQLite database exposed to a local open-weight LLM through the Model Context
Protocol (MCP), behind a deterministic access-control layer that the model cannot influence.

- All data is synthetic. No real patient data, ever.
- Runtime is local-only: no cloud model providers, no telemetry.
- No diagnostic or treatment functionality; this is not a medical device.
- The model never authorizes access; security decisions are made in code.

## Status: M1 (synthetic dataset and ETL)

Implemented: deterministic synthetic source generation, a validating ETL into a normalized
SQLite database, a data-quality report, and the CLI below. Not implemented: MCP tools, the
security layer, cohort suppression, and any LLM integration.

| Document | Contents |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | Components, data flow, trust boundaries |
| [docs/threat-model.md](docs/threat-model.md) | Threats, mitigations, residual risk |
| [docs/roadmap.md](docs/roadmap.md) | Milestones and acceptance criteria |
| [data/README.md](data/README.md) | Synthetic data strategy, source schemas, edge cases |
| [data/schema.md](data/schema.md) | SQLite schema, constraints, query notes |
| [AGENTS.md](AGENTS.md) | Working agreements for coding agents |

## Quick start

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --locked

# 1. generate the synthetic sources (default seed 20240601)
uv run python -m clinical_data_mcp generate

# 2. build data/build/clinical.sqlite3 and data/build/data_quality.json
uv run python -m clinical_data_mcp build

# 3. print the data-quality summary
uv run python -m clinical_data_mcp report

uv run pytest
uv run ruff check .
```

All paths are flags: `generate --out DIR --seed N`, `build --source DIR --db FILE --report FILE`,
`report --report FILE`.

## Installation

```bash
uv sync --locked   # reproducible install from uv.lock
```

`uv.lock` pins every transitive dependency. CI runs `uv sync --locked`, so a lockfile that
does not match `pyproject.toml` fails the build.

## Dependency policy

Runtime dependencies are added only when a milestone actually uses them. The lockfile
currently pins the build backend and the development tools (pytest, ruff).

MCP SDK: `mcp` 2.3.0 is the current stable release of the official Python SDK (requires
Python >= 3.10). It will be added in M2, when the server and tools exist, and pinned then.

## Layout

```
src/clinical_data_mcp/
  __main__.py    argparse CLI: generate | build | report
  synthetic.py   seeded generator for the four source files
  etl.py         validation, normalisation, loading, data-quality report
  schema.py      DDL + read-only connection helper
tests/
  test_smoke.py  package entry point
  test_etl.py    fixtures-driven ETL behaviour
  fixtures/      clean/ and malformed/ hand-written sources
data/            generated sources and build output (gitignored), plus docs
docs/            architecture, threat model, roadmap
```

## Limitations

- No MCP server, tools, security layer, suppression or model integration yet.
- No authentication, no audit log, no authorization logic exists yet.
- The ETL is a batch build step, not an incremental or streaming pipeline: it rebuilds the
  whole database each run.
- Synthetic data will not be clinically valid and must not be used for inference about real
  populations.
- This project does not claim GDPR compliance, clinical validation or production readiness.
