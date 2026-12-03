# Security Policy

## Scope

ClinicalDataMCP is a local synthetic-data research demonstrator. It is not a clinical
application, has no production security certification, and must not be used with real patient
data. All data is generated from a fixed seed and is synthetic. The project also makes no GDPR
compliance, clinical validation or formal anonymity claim.

## Supported versions

Only the current repository release is supported. There are no maintained release branches and no
backports; fixes land on the default branch.

## Reporting a vulnerability

Please report suspected vulnerabilities through GitHub private vulnerability reporting
(**Security** → **Advisories** → **Report a vulnerability**) if it is enabled for this
repository. If it is not available, open a regular issue describing the affected behavior
without exploit details and note that a private channel is needed. Do not open a public issue
containing a working exploit.

## Residual risks and known limitations

These are documented and accepted, not open vulnerabilities:

- **Differencing.** Threshold `k`-cell suppression bounds single released cells, not the number
  of queries. Two overlapping allowed queries can isolate a patient's contribution; the server
  keeps no query history and enforces no budget. No differential privacy is claimed.
- **Upstream MCP SDK limitation.** `mcp==2.3.0` rejects and then stops reading a JSON-RPC request
  whose `id` is neither string nor integer. Impact here is local denial of service only: one
  loopback peer, and a fresh server per question.

The full threat model, controls and residual-risk list are in
[docs/threat-model.md](docs/threat-model.md).
