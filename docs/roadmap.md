# Roadmap

Each milestone is done when its acceptance criteria hold and CI is green. Later
milestones are deliberately vague until the data schema is fixed in M1.

## M0: Repository foundation (current)

Deliverables: packaging with a locked dependency set, src layout, smoke test, CI, and the
design documents (architecture, threat model, this file, data strategy).

Acceptance criteria:

- `uv sync --locked` installs cleanly; `uv.lock` is present and matches `pyproject.toml`.
- `python -m clinical_data_mcp` exits 0.
- `pytest` passes.
- `ruff check` and `ruff format --check` pass.
- No runtime dependencies; no credentials; no network calls at runtime.
- Documentation matches the implemented code.

## M1: Synthetic clinical dataset and ETL

Seeded generator for synthetic patients, encounters, diagnoses and PFT results; deterministic
ETL into a normalized SQLite file; schema documented; row-count fixtures for tests.

## M2: Typed read-only MCP tools

Official MCP Python SDK (pinned), stdio server, four to five tools from
`docs/architecture.md`, JSON Schema validation, read-only DB connection, contract tests.

## M3: Security and privacy controls

Parameter allow-lists, small-cell suppression, audit logging without raw records, fail-closed
error handling, adversarial tests for each threat in `docs/threat-model.md`.

## M4: Local LLM integration

llama.cpp with a quantized Qwen model on loopback, thin MCP client, transcript fixtures,
documented hardware and quantization choice.

## M5: Evaluation

Functional accuracy against known cohort answers, security tests from M3 under adversarial
prompting, and a short usability study of tool selection quality.

## M6: Portfolio release

README with demo, screenshots or transcripts, architecture and threat-model writeups,
reproducible setup instructions, tagged release.

## Cross-cutting rules

- Local-only runtime; no cloud model providers or telemetry.
- Synthetic data only.
- Security decisions stay deterministic and outside the model.
- No new dependency without a milestone that uses it.
