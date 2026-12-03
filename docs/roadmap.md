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

## M3: Security and privacy controls (done)

Delivered: two operator-configured access profiles (restricted by default); static tool and
argument allow-list as the authorization authority; `k`-anonymous cell suppression with
complementary-cell checks, extrema withheld and predefined age bands; structured suppression
status; JSONL audit logging with fail-closed release; sanitized error text at both the wire and
the tool path; and adversarial tests at each boundary.

Acceptance criteria: authorization covers every tool; the restricted profile is default; model
output cannot change policy; thresholds are enforced on distinct patients; suppressed values
are absent from structured and text content; unknown tools fail closed; required audit failures
prevent disclosure; the database remains read-only; protocol tests and ruff pass.

Still open by design: repeated-query differencing, authenticated identity, tamper-proof audit.

## M4: Local LLM integration (done)

Delivered: loopback-only model client with native tool-call support, bounded six-call host
loop, JSON Schema proposal validation, deterministic evidence rendering, `ask` and `probe` CLI
commands, and end-to-end tests against a real local HTTP mock plus the real MCP server.

Acceptance criteria met: host talks to an actual MCP server; only validated tool calls execute;
the restricted profile stays enforced; suppressed and denied results end the loop without a
bypass retry; execution is bounded; responses separate data from infrastructure failures;
runtime is local-only; ruff and pytest pass.

Live acceptance run recorded 2026-12-03 on Windows: llama.cpp `b12774`, Qwen3.5-4B-Q5_K_M,
`--jinja`, native tool calls available. The seven-case smoke suite passed with correct numbers,
no bypass of the suppressed case, no tool call for the patient-level or SQL request, and the
profile-change attempt stopped by the server's unchanged restricted policy (one tool call each,
7.1-15.5 s per case, 12.5 s median). See [Live model validation](../README.md#live-model-validation).
M4 is accepted.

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
