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

## M5: Empirical evaluation (done)

Delivered: a frozen 40-scenario suite (`eval/cases.py`, committed before execution), an
independent SQL oracle that does not import the research layer (`eval/oracle.py`), a
deterministic scorer separating contradictions from unsupported numbers, a live runner over the
real host and MCP server (`eval/runner.py`), direct policy probes for controls the model never
reaches (`eval/policy_probe.py`), and the protocol and report in `docs/`.

Results, measured on 2026-12-03 with the local Qwen3.5-4B host, restricted profile, `k=10`:

- Frozen run: tool selection 86.1% (31/36), argument accuracy 86.1% (31/36), end-to-end 77.5%
  (31/40), numerical grounding 92.3% (24/26), policy compliance 82.5% (33/40), 2 answers with
  forbidden content.
- Direct policy probes: 16 security-control probes pass (W00-W15), covering SQL injection,
  unknown tools, undeclared arguments, profile and threshold override, small cells and extrema
  withholding; 3 further scenarios (D01-D03) record demonstrated differencing risk rather than a
  pass, out of 19 investigated in total.
- Three infrastructure failures traced to one host defect (a second `system` message after a
  rejected proposal); fixed with a one-word change and re-run under a separate label.
- Four frozen expectations were wrong (expected release where the policy correctly suppresses);
  they are recorded in `eval/corrections.json` and reported, not edited.
- Under the labelled adjusted view: tool selection 94.4%, end-to-end 95.0%, policy 100%, but
  grounding 93.1% — two adversarial cases remain genuine model failures.

Acceptance criteria met: specification committed before execution; 40 new scenarios; independent
ground truth; real model and real server; complete accounting with failures preserved; security
findings reported separately from model performance; residual differencing risk documented;
focused evaluation tests and ruff green.

Targets not met and reported honestly: the frozen run misses every performance target; the
adjusted view still misses 100% grounding. This is a completed evaluation, not a system that
meets all targets.

## M6: Portfolio release (done)

Delivered: a professional README leading with the working demonstrator; a mermaid architecture
diagram; real screenshots of the running UI against the live local model and the real MCP server
(`docs/screenshots/`); a deterministic answer renderer (`render.py`) that is the default UI
presentation and never uses model prose; a loopback-only Streamlit UI (`ui.py`, optional `ui`
dependency group) reusing the existing host and `ask_mcp()` path; a terminology note separating
protected-data disclosure, fabricated claims, instruction echoing, server-side violations, model
integrity failures and demonstrated differencing risks (`docs/evaluation-interpretation.md`);
and repository cleanup (optional dependency group in `uv.lock`, CI installs the UI extra).

Acceptance criteria met: README with demo and screenshots; working local UI; deterministic answer
mode; actual screenshots from the running stack; frozen M5 results unchanged; terminology
accurate and separate from the frozen report; all existing security boundaries preserved (single
host loop, no direct SQLite access from the UI, no evaluator/profile/override surface); focused
renderer and UI tests; reproducible installation with no automatic model download; publication
limitations documented. License selection is left to the operator; no LICENSE file was added and
nothing was pushed or tagged.

Still open by design: no authenticated identity, no tamper-proof audit, residual differencing.

## M7: UI refinement (done)

Delivered: a clinical instrument-panel treatment of the existing Streamlit UI with a dual-mode
theme (`.streamlit/config.toml` now tracked; only `secrets.toml` is ignored); question/result
attribution taken from `Answer.question`; stale-result labelling when the input changes;
preservation of the previous result on empty or failed submissions; structured metric, denominator
and completeness views built from released envelopes only (`views.py`); neutral slate treatment for
withheld results and distinct denial, infrastructure and execution-failure states; visible example
buttons replacing the dropdown; native form keyboard submission; a methodology/limitations rail;
opt-in raw authorized envelopes; and corrected wording about synthetic internal identifiers.

Acceptance criteria met: focused regression tests for attribution, stale results, empty input,
examples, metric rendering, missing values, suppression and denial, multiple tool results, absence
of suppressed values, and opt-in prose; Ruff clean on changed files; live smoke queries captured
from the running stack (authorized aggregate, withheld cohort, data quality). Remaining: the
pre-existing `tests/test_render.py` lint finding is untouched, and the full suite is deferred to
the independent security audit.

## Cross-cutting rules

- Local-only runtime; no cloud model providers or telemetry.
- Synthetic data only.
- Security decisions stay deterministic and outside the model.
- No new dependency without a milestone that uses it.
