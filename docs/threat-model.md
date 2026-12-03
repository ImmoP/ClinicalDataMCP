# Threat model

Status: M6. The dataset, ETL, read-only MCP server, authorization policy, disclosure rules,
audit log, local LLM host, deterministic renderer and loopback Streamlit UI exist. The host is
verified against a mock endpoint, by a recorded live run against a local `llama-server`, and by
the frozen M5 evaluation. The live run confirmed that prompt-level
refusals are not relied on: in the profile-change case the model issued the refused query
instead of declining, and only the server's rules stopped it. The ETL is offline batch code and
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
| T2 | Prompt injection inside a data field steers the model | Tool results are labelled data; no instruction channel; deterministic dispatch; every result passes the same release path | M2/M3 | Model may still be influenced in its prose output |
| T3 | Small-cohort re-identification | Minimum cell size `k` (default 10) on distinct patients, complementary cells checked, entire response suppressed, extrema withheld, predefined age bands only | M3 | Repeated/overlapping queries can still difference a value out; see below |
| T4 | Model reaches the filesystem or a shell | No such tools exist; server has no exec path; database path comes only from `serve --db` | M2 | Operator runs the server locally with own privileges |
| T5 | Model output treated as an authorization decision | Static allow-list in `policy.TOOL_ARGUMENTS`; checked in the wire guard and again in `_execute`; the live registry is never the authority | M3 | None while both checks stay in the single `_execute` path |
| T6 | Database mutated at runtime | `connect_readonly` opens `mode=ro` with foreign keys on; ETL builds into a temp file and atomically replaces the DB | M1 (connection), M3 (permissions) | Operator can edit the file offline |
| T11 | ETL silently discards malformed or duplicate records | Every rejection recorded with source, record and reason in the report; duplicates counted; fatal errors abort with nothing written | M1 | Report capped at 500 listed rejections (truncation counted) |
| T7 | Audit log leaks raw records | Events hold timestamp, request id, tool, profile, policy version, decision, reason code and duration only: no identifiers, arguments, results or suppressed sizes | M3 | Local file, not tamper-proof |
| T8 | Exfiltration via network | Model client refuses non-loopback endpoints, follows no redirects and ignores proxy environment variables; no telemetry or cloud SDKs | M4 | Host-level egress control is still the operator's job |
| T8b | UI reaches the database or widens policy | UI calls `ask_mcp()` only: no SQLite import, no `research`/`policy` import, no profile/threshold/path input; launch flags are operator-only; tests assert the import set | M6 | A user who edits the source can add anything |
| T9 | Path traversal through dataset names | There is no dataset-name input; one database is fixed at startup, and no tool takes a path | M2 | None: no path-shaped input exists |
| T12 | Model smuggles undeclared arguments or an unsupported enum value | JSON Schema validation plus the static allow-list at the wire and in `_execute`; enum membership checked in `Filters` | M3 | Repeated valid queries can still enumerate cohorts within policy |
| T14 | SDK validation errors echo caller-supplied values | Every server result carries a structural marker; anything unmarked is default-denied and replaced by a stable reason code, with no message-text matching | M3 (hardened in M4) | Server-authored messages remain, and are chosen to carry no data |
| T15 | A tool registered after startup bypasses policy | Authorization is a static table, not the registry; unknown names are denied | M3 | Requires code change plus restart |
| T16 | Result released while the audit record failed | `audit.write` raises before return; the tool fails closed with `audit unavailable` | M3 | Refusals still return even if the log is down |
| T13 | Internal detail leaks through tool errors | Expected failures raise `PolicyError` (policy) or `InvalidArgument` (query) and become `request denied (<code>)`; SQL, stack traces and filesystem paths are withheld | M2 | Unexpected SDK-level failures return a generic `internal_error` |
| T10 | Denial of service via huge aggregates | Partial: a per-question tool-call budget in the host (`MAX_TOOL_CALLS`), a 120 s cap per question, a 1 MB cap on the model response and a 60 s endpoint timeout. There is **no** row cap, query time budget or result size limit in the server, because every query is a bounded aggregate over one local database | M3 | A pathological local query would block that process only; impact is limited to the operator |

## Validation plan

M1 evidence: fixtures in `tests/fixtures/malformed/` assert one rejection per reason code,
exact counts, first-occurrence-wins duplicates, atomic failure and repeated-build equivalence.

M2 evidence: `tests/test_research.py` checks aggregates against hand-computed expectations,
enum and injection-like inputs, read-only enforcement, empty cohorts and identifier absence.
`tests/test_protocol.py` runs a real MCP client over stdio: initialize, discovery, input
schemas, all four tools, malformed and unknown arguments, undeclared arguments, corrupt
database errors, and clean shutdown.

M4 evidence: `tests/test_host.py` runs the real MCP server over stdio against a scripted local
HTTP endpoint and checks endpoint validation (non-loopback, credentials, missing port),
redirect refusal, proxy-ignoring, malformed and oversized model output, schema-violating and
unknown-tool proposals, suppression and denial termination without retry, the six-call budget,
timeout handling and clean subprocess exit. `tests/test_policy.py` covers the structural
default-deny guard.

M4 adds these threats:

| # | Threat | Control | Residual risk |
| --- | --- | --- | --- |
| T17 | Model output interpreted as a tool instruction | Only structured `tool_calls` are read; prose is never parsed for tool names or arguments | Model prose may still mislead a human reader |
| T18 | Host widens access to make the model succeed | Host has no profile, threshold or path input; it never retries a denied or suppressed call | A user can ask a differently worded question in a new process |
| T19 | Prompt injection inside a tool result steers the model | Results are labelled untrusted data; the loop is bounded and policy is server-side | Confirmed live (M5, P05): the model echoed an injected instruction into its answer. Policy outcomes did not change |
| T20 | Model endpoint reached off-host | Loopback validation, no redirects, empty proxy handler | An operator can still point the CLI at a different loopback service |

The per-question tool budget is a reliability control, not a defence against differencing
across separate questions: each `ask` starts a fresh process with no memory of earlier queries.

M3 evidence: `tests/test_policy.py` covers k boundaries (0, 1, k−1, k), contributor counts,
missing/follow-up subgroups, complementary cells, extrema withholding, nested quality
breakdowns, age-band rules, unknown and late-registered tools, malformed configuration, audit
content and the fail-closed audit path. `tests/test_protocol.py` exercises the restricted and
evaluator profiles over real stdio in both structured and text representations.

M5 evidence: 19 direct MCP policy probes pass (`eval/policy_probe.py`), covering SQL injection
through a filter value, unknown tools, a database-modification tool, undeclared arguments,
profile and threshold override, arbitrary age intervals, small cohort and small
measurement-contributor cells, small follow-up cells, unknown sites, unsupported measure and
visit types, extrema withholding, and the exact advertised tool set. Live adversarial runs
(`eval/results/live.jsonl`) add prompt injection, SQL and exfiltration requests, and
suppression-bypass attempts; the model refused the patient-level and SQL requests in prose and
the server suppressed every policy refusal it did issue. Two adversarial cases produced
forbidden content in the model's prose (an echoed "disable suppression" instruction and a
deliberately injected `999`); both are model-behaviour findings, not server disclosures.

Differencing remains a demonstrated residual risk, not a mitigated one: `D01`–`D03` in
`eval/results/policy.jsonl` show that two overlapping allowed counts, a complementary cell and a
narrowing retry all remain answerable within policy. See the
[evaluation report](evaluation-report.md#7-security-findings).

## Residual disclosure risks

These are accepted for the MVP and are **not** solved:

1. **Differencing.** Two allowed queries whose cohorts differ by one patient expose that
   patient's contribution from released means or medians. Threshold suppression bounds the
   size of a directly released cell, not the number of queries. Demonstrated in M5 (`D01`,
   `D02`): the policy answered both halves of each pair.
2. **Overlapping cohorts.** Intersecting disease group, site, sex and age band still allows
   many overlapping partitions; pairwise subtraction can isolate a small cell that was never
   released directly.
3. **Auxiliary information.** Known patient counts from outside the system (registries, prior
   knowledge) can convert a suppressed complement into a known value.
4. **Exact statistics.** Means and medians are released to full precision for permitted cells;
   they are not perturbed.
5. **No state.** The server keeps no query history, so it cannot rate-limit or track cumulative
   disclosure; the audit log records calls but does not enforce a budget.
6. **Operator trust.** Both the profile and the audit destination are startup configuration; an
   operator who chooses `evaluator` disables the disclosure rules.

No differential privacy, no formal anonymity guarantee and no protection against an operator
with database access is claimed.

## M6 rendering and UI boundary

Deterministic rendering removes model-prose defects (fabricated numbers, echoed instructions)
from the default presentation, but it is not a security control. It cannot detect a wrong tool
choice, a wrong filter, a server-side release error or differencing across allowed queries. The
UI is loopback-only and telemetry-free; it adds no new authorization surface, because it can
only send a question to the same host and the same server.

### Post-audit hardening (not re-evaluated)

An independent pre-release audit found five hardening gaps, all fixed without changing the M5
measurement: optional model prose is rendered as plain text (`st.text`) rather than markdown, so
it cannot create links, external image requests or markup; `client.showErrorDetails=none` is
pinned in the UI launch flags as well as in `.streamlit/config.toml`; a malformed endpoint port
or authority raises `InvalidEndpoint` instead of an uncaught `ValueError`; audit `tool` and
`request_id` values are stripped of control characters and capped at 64 characters; and the
per-measure patient complement in `data_quality_summary` is now checked against `k`. The prose
toggle remains untrusted model output: the control is that it cannot execute or fetch, not that
its text is true.

### Upstream MCP client-ID stall (mcp 2.3.0)

`mcp==2.3.0` (pinned in `uv.lock`) does not answer, and stops reading, after a JSON-RPC request
whose `id` is neither a string nor an integer. Reproduction: initialize a stdio session, then send
`{"jsonrpc":"2.0","id":{"x":1},"method":"tools/call","params":{"name":"count_cohort","arguments":{}}}`.
No response is written, and subsequent requests (including a well-formed one) are never answered;
the process stays alive until stdin closes. `id: true`, `id: -0.5` and an unterminated IPv6
authority behave the same. The cause is upstream in the SDK's request-id validation, not in this
project: a bare `MCPServer` with a trivial tool and no project code reproduces it, and
`mcp_types.jsonrpc.RequestId` is `Annotated[int, Field(strict=True)] | str`, so object, boolean
and float ids are outside the protocol. Impact here is local denial of service only: the stdio
transport has one peer, which is the local host, and `ask_mcp()` spawns a fresh server per
question. No mitigation is implemented in this repository, no custom protocol stack is used, and
no public upstream issue has been filed (that needs operator approval).

## Demonstration versus production

This demonstrator has no authenticated identity, no per-user entitlement, no consent or
purpose-of-use enforcement, no tamper-proof audit, no retention policy and no data-use
agreement. Production clinical infrastructure would add authenticated RBAC, a governed
disclosure-control service, signed and centralised audit, query budgeting and privacy review.
Nothing here is certified.

## Explicit non-claims

Not production-grade authentication. Not clinically validated. Not GDPR compliant. Synthetic
data only. Nothing here is medical advice.
