# Threat model

Status: M2. The dataset, ETL and read-only MCP server exist. Model-facing controls split
across M2 (no SQL/path/shell surface, read-only connection, argument allow-list, sanitized
errors) and M3 (suppression, authorization, audit). The ETL itself is offline batch code and
is not exposed to the model.

Scope: a single-user, local-only demonstrator over synthetic data. Out of scope:
multi-tenant hosting, real clinical data, regulatory compliance claims.

## Assets

- Synthetic patient records in SQLite (low sensitivity, but the project models handling of
  sensitive data).
- The access policy defined by the operator.
- Audit log integrity.
- The integrity of tool results the model consumes.

## Threats and mitigations

| # | Threat | Control | Milestone | Residual risk |
| --- | --- | --- | --- | --- |
| T1 | Model generates SQL to widen its access | No SQL in tool inputs; server owns all statements; `research.py` holds predefined parameterized SQL | M2 | New tools could widen scope if reviewed carelessly |
| T2 | Prompt injection inside a data field steers the model | Tool results wrapped and labelled as data; no instruction channel; deterministic tool dispatch | M3 | Model may still be influenced in its prose output |
| T3 | Small-cohort re-identification | Minimum cell size, suppression, no free-form filters on quasi-identifiers | M3 | Repeated queries can triangulate; documented, not solved |
| T4 | Model reaches the filesystem or a shell | No such tools exist; server has no exec path; database path comes only from `serve --db` | M2 | Operator runs the server locally with own privileges |
| T5 | Model output treated as an authorization decision | Policy evaluated in code before the query runs; `ArgumentPolicy` is the single middleware choke point for every tool call | M2 (hook) / M3 (full policy) | None if enforced at one choke point |
| T6 | Database mutated at runtime | `connect_readonly` opens `mode=ro` with foreign keys on; ETL builds into a temp file and atomically replaces the DB | M1 (connection), M3 (permissions) | Operator can edit the file offline |
| T11 | ETL silently discards malformed or duplicate records | Every rejection recorded with source, record and reason in the report; duplicates counted; fatal errors abort with nothing written | M1 | Report capped at 500 listed rejections (truncation counted) |
| T7 | Audit log leaks raw records | Log tool name, parameter hash, row count, suppression flag only | M3 | Parameters may still be identifying if the schema allows it |
| T8 | Exfiltration via network | Runtime binds loopback only; no telemetry; no cloud SDKs | M4 | Host-level egress control is the operator's job |
| T9 | Path traversal through dataset names | There is no dataset-name input; one database is fixed at startup, and no tool takes a path | M2 | None: no path-shaped input exists |
| T12 | Model smuggles undeclared arguments or an unsupported enum value | JSON Schema validation plus middleware allow-list; enum membership checked in `Filters` and query functions | M2 | Repeated valid queries can still enumerate cohorts; addressed in M3 |
| T13 | Internal detail leaks through tool errors | Expected failures raise `ToolError` with a short message; SQL, stack traces and filesystem paths are withheld | M2 | Unexpected SDK-level failures return a generic message with no detail |
| T10 | Denial of service via huge aggregates | Row caps, query time budget, result size limit | M3 | Local process; impact limited to the operator |

## Validation plan

M1 evidence: fixtures in `tests/fixtures/malformed/` assert one rejection per reason code,
exact counts, first-occurrence-wins duplicates, atomic failure and repeated-build equivalence.

M2 evidence: `tests/test_research.py` checks aggregates against hand-computed expectations,
enum and injection-like inputs, read-only enforcement, empty cohorts and identifier absence.
`tests/test_protocol.py` runs a real MCP client over stdio: initialize, discovery, input
schemas, all four tools, malformed and unknown arguments, undeclared arguments, corrupt
database errors, and clean shutdown.

M5 evaluates the rest: adversarial prompts attempting SQL, path access, cohort enumeration and
log leakage; verification that suppression triggers at the boundary; and a usability pass over
the tool descriptions.

## Explicit non-claims

Not production-grade authentication. Not clinically validated. Not GDPR compliant. Synthetic
data only. Nothing here is medical advice.
