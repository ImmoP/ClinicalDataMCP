# ClinicalDataMCP

Local-first MCP demonstrator for secure access to **synthetic** clinical research data.

The project is a portfolio artifact for medical data science work: it shows a normalized
clinical SQLite database exposed to a local open-weight LLM through the Model Context
Protocol (MCP), behind a deterministic access-control layer that the model cannot influence.

- All data is synthetic. No real patient data, ever.
- Runtime is local-only: no cloud model providers, no telemetry.
- No diagnostic or treatment functionality; this is not a medical device.
- The model never authorizes access; security decisions are made in code.

## Status: M2 (read-only MCP tools)

Implemented: deterministic synthetic source generation, a validating ETL into a normalized
SQLite database, a data-quality report, and a local MCP server exposing four typed read-only
research tools over stdio. Not implemented: small-cohort suppression, authorization, audit
logging (M3), and any LLM client (M4).

> **Synthetic data only.** M2 is not approved for access to real clinical data, and nothing
> here is clinical advice.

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

# 4. serve the four read-only MCP tools over stdio (waits for an MCP client)
uv run python -m clinical_data_mcp serve --db data/build/clinical.sqlite3

uv run pytest
uv run ruff check .
```

All paths are flags: `generate --out DIR --seed N`, `build --source DIR --db FILE --report FILE`,
`report --report FILE`, `serve --db FILE`.

## MCP server

Startup takes the database path from the operator (`serve --db`), never from the model. The
server speaks MCP over stdin/stdout; protocol messages own stdout, application logging goes to
stderr. Any MCP client can connect, for example the SDK's own client:

```python
from mcp import ClientSession, StdioServerParameters, stdio_client

params = StdioServerParameters(
    command="uv",
    args=[
        "run",
        "python",
        "-m",
        "clinical_data_mcp",
        "serve",
        "--db",
        "data/build/clinical.sqlite3",
    ],
)
async with stdio_client(params) as (read, write):
    async with ClientSession(read, write) as session:
        await session.initialize()
        tools = await session.list_tools()
        result = await session.call_tool("count_cohort", {"disease_group": "IPF"})
        print(result.structured_content)  # {'patient_count': 220, 'filters': {...}}
```

Representative structured results from the full synthetic dataset (seed 20240601):

```json
{"patient_count": 220, "filters": {"disease_group": "IPF"}}

{"measure": "fvc_percent_predicted", "visit_type": "6_month", "unit": "%",
 "cohort_patients": 220, "eligible_patients": 198, "patients_without_visit": 22,
 "visits_in_scope": 198, "patients_with_measurement": 187, "missing_measurements": 11,
 "mean": 78.09, "median": 76.9, "minimum": 49.3, "maximum": 105.7,
 "filters": {"disease_group": "IPF"}}

{"eligible_baseline_patients": 500,
 "intervals": [
   {"visit_type": "6_month", "observed_patients": 440, "missing_patients": 60,
    "completeness_percent": 88.0},
   {"visit_type": "12_month", "observed_patients": 410, "missing_patients": 90,
    "completeness_percent": 82.0}],
 "filters": {}}
```

### Tools

All tools are read-only, deterministic, aggregate-only, and return structured JSON. Filters
are validated against the schema's enums; unknown sites, measures, visit types, age bounds and
undeclared arguments are rejected as tool errors. Responses never contain patient, visit or
observation identifiers.

| Tool | Inputs | Output |
| --- | --- | --- |
| `count_cohort` | `disease_group`, `site_id`, `sex`, `age_min`, `age_max` (all optional) | distinct patient count, applied filters |
| `summarize_measure` | `measure`, `visit_type` (required); `disease_group`, `site_id` (optional) | cohort and visit denominators, stored vs missing measurements, mean/median/min/max, unit, applied filters |
| `followup_completeness` | `disease_group`, `site_id` (optional) | baseline cohort size, observed/missing patients per interval, completeness %, applied filters |
| `data_quality_summary` | none | row counts, expected vs stored vs missing observations, per-measure and per-visit-type breakdown |

Enumerations: `disease_group` ∈ `IPF`, `SSc-ILD`, `HP`, `other ILD`; `sex` ∈ `female`, `male`;
`visit_type` ∈ `baseline`, `6_month`, `12_month`; `measure` ∈ `fvc` (unit `L`),
`fvc_percent_predicted`, `dlco_percent_predicted` (unit `%`); `age_min`/`age_max` ∈ 18–110.
`site_id` must be one of the three database sites (`s01`, `s02`, `s03`); an unknown site is
rejected rather than silently matching nobody.

Denominators are explicit, because the database cannot distinguish why a measurement is
absent:

- `cohort_patients` — patients matching the filters.
- `eligible_patients` — cohort patients with at least one visit of the requested type.
  Patients with no such visit appear in `patients_without_visit` and are **not** counted as
  missing measurements.
- `visits_in_scope` — visits of the requested type for eligible patients.
- `missing_measurements` — `visits_in_scope - stored rows`. This includes both source records
  stored as explicit nulls and source records that never existed; the ETL discarded the
  difference.
- Statistics cover stored values only and are `null` (never `NaN` or infinity) when there are
  none.
- Follow-up completeness is observed patients over the filtered baseline cohort; with an empty
  cohort the percentage is `null` and all counts are zero.

Errors are returned as MCP tool errors with a short message. They contain no SQL, stack traces
or filesystem paths.

### M2 security boundaries

- Read-only SQLite connection (`mode=ro`) per call, via `schema.connect_readonly`.
- No SQL, shell, filesystem or arbitrary-path tool; the database path is fixed at startup.
- All statements are predefined in `research.py`; values are bound parameters, never
  interpolated.
- Filter values are checked against schema enums before any query runs.
- A middleware choke point (`server.ArgumentPolicy`) rejects arguments the tool did not
  declare, and is where M3 will apply cohort suppression, authorization and audit logging.
- Aggregate results only: no patient-level rows and no identifiers.

M3 adds small-cohort suppression, a common authorization policy and audit logging. Until then,
counts for very small cohorts (for example `other ILD`, 12 patients) are returned unsuppressed.
`tests/test_protocol.py` drives a real client over stdio for discovery, every tool, invalid
input and clean shutdown; a manual smoke run against the full dataset is described below.

## Installation

```bash
uv sync --locked   # reproducible install from uv.lock
```

`uv.lock` pins every transitive dependency. CI runs `uv sync --locked`, so a lockfile that
does not match `pyproject.toml` fails the build.

## Dependency policy

Runtime dependencies are added only when a milestone actually uses them, and pinned in
`uv.lock`.

| Dependency | Version | Why |
| --- | --- | --- |
| `mcp` | 2.3.0 | official MCP Python SDK; stdio server and client session (requires Python >= 3.10) |
| `pytest` (dev) | >= 8.3 | tests |
| `ruff` (dev) | >= 0.17 | lint and format |

No web framework, ORM or agent framework is used. Transport is local stdio only.

## Layout

```
src/clinical_data_mcp/
  __main__.py    argparse CLI: generate | build | report | serve
  synthetic.py   seeded generator for the four source files
  etl.py         validation, normalisation, loading, data-quality report
  schema.py      DDL, enum constants + read-only connection helper
  research.py    parameterized aggregate queries and typed results (no MCP)
  server.py      MCP stdio server, four tools, argument policy choke point
tests/
  test_smoke.py     package entry point
  test_etl.py       fixtures-driven ETL behaviour
  test_research.py  aggregates over a hand-computed research fixture
  test_protocol.py  real MCP client session over stdio
  fixtures/         clean/, malformed/, research/ hand-written sources
data/            generated sources and build output (gitignored), plus docs
docs/            architecture, threat model, roadmap
```

## Limitations

- No LLM client or model integration yet (M4).
- No authentication, no audit log, no authorization logic and no small-cohort suppression yet
  (M3). Counts over small cohorts are returned as-is.
- The normalized database cannot separate explicit-null source records from absent source
  records; only their combined count is available.
- The MCP server holds one read-only connection per tool call; the database file must exist
  before startup.
- The ETL is a batch build step, not an incremental or streaming pipeline: it rebuilds the
  whole database each run.
- Synthetic data will not be clinically valid and must not be used for inference about real
  populations.
- This project does not claim GDPR compliance, clinical validation or production readiness.
