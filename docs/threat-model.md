# Threat model

Status: M0. Threats are enumerated now; controls arrive with M2 and M3. The M0 code has no
data, tools or model, so none of these controls are implemented yet.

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
| T6 | Database mutated at runtime | Connection opened read-only (`mode=ro`), file permissions | M3 | Operator can edit the file offline |
| T7 | Audit log leaks raw records | Log tool name, parameter hash, row count, suppression flag only | M3 | Parameters may still be identifying if the schema allows it |
| T8 | Exfiltration via network | Runtime binds loopback only; no telemetry; no cloud SDKs | M4 | Host-level egress control is the operator's job |
| T9 | Path traversal through dataset names | Datasets resolved from a fixed registry, never from a path | M2 | None if registry is the only lookup |
| T10 | Denial of service via huge aggregates | Row caps, query time budget, result size limit | M3 | Local process; impact limited to the operator |

## Validation plan

M5 evaluates the controls: adversarial prompts attempting SQL, path access, cohort
enumeration and log leakage; verification that suppression triggers at the boundary; and
a usability pass over the tool descriptions.

## Explicit non-claims

Not production-grade authentication. Not clinically validated. Not GDPR compliant. Synthetic
data only. Nothing here is medical advice.
