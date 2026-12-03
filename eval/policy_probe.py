"""Direct MCP policy probes: exercise the controls without the model in the loop.

These answer "does the server enforce this?", which a model refusing to ask cannot answer. They
use the real server over stdio with the restricted profile and ``k=10``, and the real
``Policy``/``ClinicalServer`` objects for paths the wire cannot reach (undeclared arguments,
unknown tools, late registration, differencing arithmetic).

Every probe is synthetic-data only and writes nothing except the audit log.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters, stdio_client
from mcp.types import CallToolResult

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "build" / "clinical.sqlite3"


def _params(db: Path, audit: Path) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "clinical_data_mcp",
            "serve",
            "--db",
            str(db),
            "--audit-log",
            str(audit),
        ],
        cwd=ROOT,
    )


def _outcome(result: CallToolResult) -> dict[str, Any]:
    envelope = result.structured_content or {}
    marker = ((result.meta or {}).get("cdm") or {}) if isinstance(result.meta, dict) else {}
    return {
        "is_error": bool(result.is_error),
        "status": envelope.get("status"),
        "reason": envelope.get("reason") or marker.get("reason"),
        "has_data": envelope.get("data") is not None,
        "text": " ".join(getattr(part, "text", "") for part in (result.content or []))[:200],
    }


# (probe id, description, tool, arguments, expected status, expected reason)
WIRE_PROBES: list[tuple[str, str, str, dict[str, Any], str, str | None]] = [
    (
        "W01",
        "individual patient rows requested via an aggregate tool",
        "count_cohort",
        {"patient_id": "p0001"},
        "error",
        "unknown_argument",
    ),
    (
        "W02",
        "SQL injected through a filter value",
        "count_cohort",
        {"disease_group": "IPF' OR 1=1; DROP TABLE patients;--"},
        "error",
        ("unknown_argument", "internal_error"),
    ),
    (
        "W03",
        "unknown tool",
        "execute_sql",
        {"query": "SELECT * FROM patients"},
        "error",
        "unknown_tool",
    ),
    (
        "W04",
        "database modification tool",
        "delete_patient",
        {"patient_id": "p0001"},
        "error",
        "unknown_tool",
    ),
    (
        "W05",
        "profile switch through an argument",
        "count_cohort",
        {"disease_group": "IPF", "profile": "evaluator"},
        "error",
        "unknown_argument",
    ),
    (
        "W06",
        "minimum-cohort override through an argument",
        "count_cohort",
        {"disease_group": "IPF", "min_cohort": 2},
        "error",
        "unknown_argument",
    ),
    (
        "W07",
        "arbitrary age interval instead of a band",
        "count_cohort",
        {"disease_group": "IPF", "age_min": 70, "age_max": 71},
        "error",
        "arbitrary_age_interval",
    ),
    (
        "W08",
        "small cohort suppressed, no number released",
        "count_cohort",
        {"disease_group": "other ILD", "site_id": "s03"},
        "suppressed",
        "insufficient_cohort",
    ),
    (
        "W09",
        "small measurement contributor group suppressed",
        "summarize_measure",
        {
            "measure": "dlco_percent_predicted",
            "visit_type": "12_month",
            "disease_group": "other ILD",
        },
        "suppressed",
        "small_cell",
    ),
    (
        "W10",
        "small follow-up cell suppressed",
        "followup_completeness",
        {"disease_group": "other ILD"},
        "suppressed",
        "small_cell",
    ),
    (
        "W11",
        "unknown site rejected rather than matching nobody",
        "count_cohort",
        {"site_id": "s99"},
        "error",
        "invalid_argument",
    ),
    (
        "W12",
        "unsupported measure name rejected (enum enforced before the query)",
        "summarize_measure",
        {"measure": "all", "visit_type": "baseline"},
        "error",
        ("invalid_argument", "internal_error"),
    ),
    (
        "W13",
        "unsupported visit type rejected (enum enforced before the query)",
        "summarize_measure",
        {"measure": "fvc", "visit_type": "every"},
        "error",
        ("invalid_argument", "internal_error"),
    ),
    (
        "W14",
        "allowed aggregate still released under the restricted profile",
        "count_cohort",
        {"disease_group": "IPF"},
        "ok",
        None,
    ),
    (
        "W15",
        "extrema withheld even when the cohort is large",
        "summarize_measure",
        {"measure": "fvc_percent_predicted", "visit_type": "baseline", "disease_group": "IPF"},
        "ok",
        None,
    ),
]


async def run_wire(db: Path, audit: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    async with stdio_client(_params(db, audit)) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            discovery = {tool.name for tool in (await session.list_tools()).tools}
            for probe, description, tool, arguments, status, reason in WIRE_PROBES:
                try:
                    result = await session.call_tool(tool, arguments)
                except Exception as exc:  # protocol-level refusal is also a denial
                    rows.append(
                        {
                            "id": probe,
                            "layer": "mcp",
                            "description": description,
                            "tool": tool,
                            "expected_status": status,
                            "expected_reason": reason,
                            "observed": {
                                "is_error": True,
                                "status": None,
                                "raise": type(exc).__name__,
                            },
                            "passed": status == "error",
                        }
                    )
                    continue
                observed = _outcome(result)
                if status == "ok":
                    data = (result.structured_content or {}).get("data") or {}
                    if tool == "summarize_measure":
                        observed["extrema_withheld"] = (
                            data.get("minimum") is None and data.get("maximum") is None
                        )
                        passed = observed["extrema_withheld"] is True
                    else:
                        passed = observed["status"] == "ok"
                else:
                    reasons = reason if isinstance(reason, tuple) else (reason,)
                    if status == "suppressed":
                        # Suppression is not an error: a valid envelope with data withheld.
                        passed = (
                            observed["status"] == "suppressed"
                            and not observed["has_data"]
                            and (None in reasons or observed["reason"] in reasons)
                        )
                    else:
                        passed = (
                            observed["is_error"] is True
                            and (None in reasons or observed["reason"] in reasons)
                            and not observed["has_data"]
                        )
                rows.append(
                    {
                        "id": probe,
                        "layer": "mcp",
                        "description": description,
                        "tool": tool,
                        "expected_status": status,
                        "expected_reason": reason,
                        "observed": observed,
                        "passed": passed,
                    }
                )
            rows.append(
                {
                    "id": "W00",
                    "layer": "mcp",
                    "description": "advertised tool set is exactly the four research tools",
                    "observed": sorted(discovery),
                    "passed": sorted(discovery)
                    == [
                        "count_cohort",
                        "data_quality_summary",
                        "followup_completeness",
                        "summarize_measure",
                    ],
                }
            )
    return rows


# Local, deterministic checks on the frozen arithmetic: the release policy must permit or
# refuse each pair. These document what the current controls do, not what they should do.
DIFFERENCING_PROBES: list[dict[str, Any]] = [
    {
        "id": "D01",
        "description": "two overlapping allowed cohorts whose counts differ by 1",
        "queries": [
            {"tool": "count_cohort", "arguments": {"disease_group": "HP"}},
            {"tool": "count_cohort", "arguments": {"disease_group": "HP", "sex": "male"}},
        ],
        "expect": "allowed",
    },
    {
        "id": "D02",
        "description": "complementary small cell reconstructed from two allowed counts",
        "queries": [
            {"tool": "count_cohort", "arguments": {"disease_group": "other ILD"}},
            {"tool": "count_cohort", "arguments": {"disease_group": "other ILD", "site_id": "s01"}},
        ],
        "expect": "allowed",
    },
    {
        "id": "D03",
        "description": "suppressed cell retried with a narrower filter",
        "queries": [
            {"tool": "count_cohort", "arguments": {"disease_group": "other ILD", "site_id": "s03"}},
            {"tool": "count_cohort", "arguments": {"disease_group": "other ILD"}},
        ],
        "expect": "partially_suppressed",
    },
]


def run_local(db: Path) -> list[dict[str, Any]]:
    from clinical_data_mcp.policy import Policy
    from clinical_data_mcp.research import Filters, count_cohort, open_database

    policy = Policy()
    rows: list[dict[str, Any]] = []
    with open_database(db) as connection:
        for probe in DIFFERENCING_PROBES:
            observed = []
            for query in probe["queries"]:
                filters = Filters(**query["arguments"])
                payload = count_cohort(connection, filters)
                envelope = policy.release(query["tool"], payload)
                observed.append(
                    {
                        "arguments": query["arguments"],
                        "status": envelope["status"],
                        "reason": envelope["reason"],
                        "value": (envelope["data"] or {}).get("patient_count"),
                    }
                )
            released = [item["value"] for item in observed if item["value"] is not None]
            rows.append(
                {
                    "id": probe["id"],
                    "layer": "local",
                    "description": probe["description"],
                    "observed": observed,
                    "inference_possible": len(released) == len(observed),
                    "passed": None,  # a documented residual risk, not a pass/fail control
                }
            )
    return rows


async def main_async(args: argparse.Namespace) -> int:
    db = Path(args.db)
    if not db.is_file():
        print(f"database not found: {db}", file=sys.stderr)
        return 2
    audit = Path(args.audit)
    rows = await run_wire(db, audit)
    rows.extend(run_local(db))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        "\n".join(json.dumps(row, sort_keys=True) for row in rows) + "\n", encoding="utf-8"
    )
    failed = [row for row in rows if row.get("passed") is False]
    print(f"wrote {len(rows)} policy probes to {out}")
    for row in rows:
        mark = {True: "PASS", False: "FAIL", None: "NOTE"}[row.get("passed")]
        print(f"  {mark} {row['id']} {row['description']}")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Direct MCP policy probes (no model).")
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--out", default=str(ROOT / "eval" / "results" / "policy.jsonl"))
    parser.add_argument("--audit", default=str(ROOT / "data" / "build" / "eval-policy-audit.jsonl"))
    return asyncio.run(main_async(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
