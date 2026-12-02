# ClinicalDataMCP

Local-first MCP demonstrator for secure access to **synthetic** clinical research data.

The project is a portfolio artifact for medical data science work: it shows a normalized
clinical SQLite database exposed to a local open-weight LLM through the Model Context
Protocol (MCP), behind a deterministic access-control layer that the model cannot influence.

- All data is synthetic. No real patient data, ever.
- Runtime is local-only: no cloud model providers, no telemetry.
- No diagnostic or treatment functionality; this is not a medical device.
- The model never authorizes access; security decisions are made in code.

## Status: M0 (repository foundation)

M0 ships only the project skeleton: packaging, locked dependencies, CI, smoke test and the
design documents below. There is no dataset, ETL, MCP server, security layer or LLM
integration yet.

| Document | Contents |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | Components, data flow, trust boundaries |
| [docs/threat-model.md](docs/threat-model.md) | Threats, mitigations, residual risk |
| [docs/roadmap.md](docs/roadmap.md) | Milestones and acceptance criteria |
| [data/README.md](data/README.md) | Synthetic data strategy |
| [AGENTS.md](AGENTS.md) | Working agreements for coding agents |

## Quick start

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --locked
uv run python -m clinical_data_mcp
uv run pytest
uv run ruff check .
```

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
src/clinical_data_mcp/   package (M0: version + module entry point)
tests/                   pytest suite (M0: smoke tests)
data/                    synthetic sources and build output (gitignored)
docs/                    architecture, threat model, roadmap
```

## Limitations

- M0 is a scaffold; nothing clinical, secure or model-driven is implemented.
- No authentication, no audit log, no authorization logic exists yet.
- Synthetic data will not be clinically valid and must not be used for inference about real
  populations.
- This project does not claim GDPR compliance, clinical validation or production readiness.
