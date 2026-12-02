# Threat model

Status: M1. The dataset and ETL exist; controls listed below still arrive with M2 and M3.
The ETL itself is offline batch code and is not exposed to the model.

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
| T1 | Model generates SQL to widen its access | No SQL in tool inputs; server owns all statements | M2 | New tools could widen scope if reviewed carelessly |
| T2 | Prompt injection inside a data field steers the model | Tool results wrapped and labelled as data; no instruction channel; deterministic tool dispatch | M3 | Model may still be influenced in its prose output |
| T3 | Small-cohort re-identification | Minimum cell size, suppression, no free-form filters on quasi-identifiers | M3 | Repeated queries can triangulate; documented, not solved |
| T4 | Model reaches the filesystem or a shell | No such tools exist; server has no exec path | M2 | Operator runs the server locally with own privileges |
| T5 | Model output treated as an authorization decision | Policy evaluated in code before the query runs | M3 | None if enforced at one choke point |
| T6 | Database mutated at runtime | `connect_readonly` opens `mode=ro` with foreign keys on; ETL builds into a temp file and atomically replaces the DB | M1 (connection), M3 (permissions) | Operator can edit the file offline |
| T11 | ETL silently discards malformed or duplicate records | Every rejection recorded with source, record and reason in the report; duplicates counted; fatal errors abort with nothing written | M1 | Report capped at 500 listed rejections (truncation counted) |
| T7 | Audit log leaks raw records | Log tool name, parameter hash, row count, suppression flag only | M3 | Parameters may still be identifying if the schema allows it |
| T8 | Exfiltration via network | Runtime binds loopback only; no telemetry; no cloud SDKs | M4 | Host-level egress control is the operator's job |
| T9 | Path traversal through dataset names | Datasets resolved from a fixed registry, never from a path | M2 | None if registry is the only lookup |
| T10 | Denial of service via huge aggregates | Row caps, query time budget, result size limit | M3 | Local process; impact limited to the operator |

## Validation plan

M1 evidence available now: fixtures in `tests/fixtures/malformed/` assert one rejection per
reason code, exact counts, first-occurrence-wins duplicates, atomic failure and repeated-build
equivalence.

M5 evaluates the rest: adversarial prompts attempting SQL, path access, cohort enumeration and
log leakage; verification that suppression triggers at the boundary; and a usability pass over
the tool descriptions.

## Explicit non-claims

Not production-grade authentication. Not clinically validated. Not GDPR compliant. Synthetic
data only. Nothing here is medical advice.
