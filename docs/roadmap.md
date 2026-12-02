# Roadmap

Each milestone is done when its acceptance criteria hold and CI is green. Later
milestones are deliberately vague until the data schema is fixed in M1.

## M0: Repository foundation (done)

Deliverables: packaging with a locked dependency set, src layout, smoke test, CI, and the
design documents (architecture, threat model, this file, data strategy).

Acceptance criteria:

- `uv sync --locked` installs cleanly; `uv.lock` is present and matches `pyproject.toml`.
- `python -m clinical_data_mcp` exits 0.
- `pytest` passes.
- `ruff check` and `ruff format --check` pass.
- No runtime dependencies; no credentials; no network calls at runtime.
- Documentation matches the implemented code.

## M1: Synthetic clinical dataset and ETL (done)

Delivered: seeded generator for 3 sites, 500 patients and longitudinal PFT measures; validating
ETL into a normalized SQLite file with explicit rejection and duplicate policies; data-quality
report; CLI (`generate`, `build`, `report`); fixtures and tests.

Acceptance criteria: end-to-end generation and build; reproducible database contents; all
relational constraints hold; invalid data handled explicitly and never silently dropped;
milli-litre conversion correct; verifiable quality statistics; ruff and pytest green.

## M2: Typed read-only MCP tools (done)

Delivered: official `mcp` SDK 2.3.0 pinned; stdio server at
`python -m clinical_data_mcp serve`; four aggregate tools (`count_cohort`,
`summarize_measure`, `followup_completeness`, `data_quality_summary`); JSON Schema inputs and
structured outputs; read-only connection per call; middleware allow-list; hand-computed
aggregate tests; and a real MCP client session over stdio in the test suite.

Acceptance criteria: pinned SDK and lockfile; initialization and discovery over the protocol;
all four tools work over the protocol; aggregates match independent expectations; invalid
inputs fail safely; the database stays read-only; no identifiers in results; no outbound
runtime calls; ruff and pytest green.

Not in M2: LLM client, UI, authorization, audit logging, small-cohort suppression.

## M3: Security and privacy controls

Parameter allow-lists, small-cell suppression, audit logging without raw records, fail-closed
error handling, adversarial tests for each threat in `docs/threat-model.md`. M2 already places
the choke point (`server.ArgumentPolicy`) and predefined SQL so M3 can enforce a common policy
before any result is released.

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
