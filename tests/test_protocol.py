"""MCP protocol integration: a real client session over stdio against the built server."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters, stdio_client
from mcp.types import CallToolResult

from clinical_data_mcp.etl import build

CLEAN = Path(__file__).parent / "fixtures" / "clean"
RESEARCH = Path(__file__).parent / "fixtures" / "research"


def _server_params(db: Path, *extra: str, audit: Path | None = None) -> StdioServerParameters:
    args = ["-m", "clinical_data_mcp", "serve", "--db", str(db), *extra]
    if audit is not None:
        args.extend(["--audit-log", str(audit)])
    return StdioServerParameters(
        command=sys.executable,
        args=args,
        cwd=Path(__file__).parent.parent,
    )


def _structured(result: CallToolResult) -> dict[str, object]:
    """The released payload of an allowed result, unwrapped from the policy envelope."""
    assert result.is_error is False, result.content
    assert result.structured_content is not None, "tool returned no structured content"
    envelope = result.structured_content
    assert envelope["status"] == "ok", envelope
    return envelope["data"]


def _envelope(result: CallToolResult) -> dict[str, object]:
    assert result.is_error is False, result.content
    assert result.structured_content is not None
    return result.structured_content


def _text(result: CallToolResult) -> str:
    return " ".join(block.text for block in result.content if block.type == "text")


def _run(db: Path, script, *extra: str, audit: Path | None = None) -> None:
    async def main() -> None:
        async with stdio_client(_server_params(db, *extra, audit=audit)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                await script(session)

    asyncio.run(main())


def test_stdio_session_initializes_discovers_and_calls_every_tool(tmp_path: Path) -> None:
    db = tmp_path / "research.sqlite3"
    build(RESEARCH, db)

    async def script(session: ClientSession) -> None:
        listing = await session.list_tools()
        tools = {tool.name: tool for tool in listing.tools}
        assert set(tools) == {
            "count_cohort",
            "summarize_measure",
            "followup_completeness",
            "data_quality_summary",
        }

        count_schema = tools["count_cohort"].input_schema
        assert set(count_schema["properties"]) == {
            "disease_group",
            "site_id",
            "sex",
            "age_band",
        }
        assert count_schema.get("required", []) == []
        disease = count_schema["properties"]["disease_group"]["anyOf"]
        assert {"const": "IPF"} in disease or "IPF" in json.dumps(disease)

        summary_schema = tools["summarize_measure"].input_schema
        assert set(summary_schema["required"]) == {"measure", "visit_type"}
        assert "age_band" in summary_schema["properties"]
        assert "age_min" not in summary_schema["properties"]
        assert tools["followup_completeness"].input_schema.get("required", []) == []
        assert tools["data_quality_summary"].input_schema["properties"] == {}
        for tool in tools.values():
            assert tool.annotations is not None and tool.annotations.read_only_hint is True

        envelope = _envelope(await session.call_tool("count_cohort", {}))
        assert envelope["profile"] == "restricted"
        assert envelope["policy_version"]
        assert envelope["status"] == "ok"
        assert envelope["data"]["patient_count"] == 5
        assert envelope["data"]["filters"] == {}

        # A one-patient cohort is suppressed; the same profile releases the five.
        small = _envelope(await session.call_tool("count_cohort", {"disease_group": "HP"}))
        assert small["status"] == "suppressed"
        assert small["reason"] == "insufficient_cohort"
        assert small["data"] is None

        measured = _structured(
            await session.call_tool(
                "summarize_measure", {"measure": "fvc", "visit_type": "baseline"}
            )
        )
        assert measured["unit"] == "L"
        assert measured["cohort_patients"] == 5
        assert measured["eligible_patients"] == 5
        assert measured["visits_in_scope"] == 5
        assert measured["patients_with_measurement"] == 5
        assert measured["missing_measurements"] == 0
        assert measured["mean"] == pytest.approx(2.48)
        assert measured["median"] == pytest.approx(2.5)
        # Restricted profile never releases extrema, even for a large cohort.
        assert measured["minimum"] is None and measured["maximum"] is None

        followup = _structured(await session.call_tool("followup_completeness", {}))
        assert followup["eligible_baseline_patients"] == 5
        intervals = {item["visit_type"]: item for item in followup["intervals"]}
        assert intervals["6_month"]["observed_patients"] == 3
        assert intervals["6_month"]["missing_patients"] == 2
        assert intervals["12_month"]["observed_patients"] == 2

        quality = _structured(await session.call_tool("data_quality_summary", {}))
        assert quality["patients"] == 5
        assert quality["visits"] == 10
        assert quality["observations"] == 26
        assert quality["expected_observations"] == 30
        assert quality["explicit_null_split_available"] is False

        empty = _structured(
            await session.call_tool(
                "summarize_measure", {"measure": "fvc", "visit_type": "12_month"}
            )
        )
        assert empty["eligible_patients"] == 2
        assert empty["mean"] == pytest.approx((2.3 + 2.0) / 2)

    # k=2 lets the five-patient fixture exercise the aggregate contracts; the suppression
    # path is still covered by the one-patient HP cohort above.
    _run(db, script, "--min-cohort", "2")


def test_protocol_rejects_malformed_and_unknown_arguments(tmp_path: Path) -> None:
    db = tmp_path / "clean.sqlite3"
    build(CLEAN, db)

    async def script(session: ClientSession) -> None:
        for arguments in (
            {"disease_group": "COPD"},
            {"sex": "other"},
            {"age_min": 10},
            {"age_min": 70, "age_max": 60},
            {"disease_group": "IPF'; DROP TABLE patients;--"},
            {"site_id": 42},
            {"nonsense": "value"},
            {"age_min": 40},
            {"age_band": "40-59", "age_min": 40},
        ):
            result = await session.call_tool("count_cohort", arguments)
            assert result.is_error is True, arguments
            assert result.structured_content is None
            text = _text(result)
            # Sanitized: no caller-supplied value, SQL, path or traceback is echoed.
            assert "Error executing tool" not in text
            assert "DROP TABLE" not in text
            assert "Traceback" not in text
            assert ".sqlite" not in text

        for arguments in (
            {"measure": "fev1", "visit_type": "baseline"},
            {"measure": "fvc", "visit_type": "3_month"},
            {"measure": "fvc; DROP TABLE observations", "visit_type": "baseline"},
            {"measure": "fvc"},
        ):
            result = await session.call_tool("summarize_measure", arguments)
            assert result.is_error is True, arguments

        unknown = await session.call_tool("run_sql", {"query": "SELECT 1"})
        assert unknown.is_error is True

        # Errors carry no SQL, paths or tracebacks.
        assert "Traceback" not in _text(unknown)
        assert "SELECT" not in _text(unknown)
        assert ".sqlite" not in _text(unknown)

        # The database is still intact and read-only after the injection attempts.
        cohort = _structured(await session.call_tool("count_cohort", {}))
        assert cohort["patient_count"] == 4

    _run(db, script, "--min-cohort", "4")


def test_protocol_restricted_profile_suppresses_small_cells(tmp_path: Path) -> None:
    db = tmp_path / "clean.sqlite3"
    audit = tmp_path / "audit.jsonl"
    build(CLEAN, db)

    async def script(session: ClientSession) -> None:
        # the "other ILD"-like tiny group does not exist in the clean fixture, so use the
        # HP patient: a one-patient cohort must be suppressed with an explicit status.
        result = await session.call_tool("count_cohort", {"disease_group": "HP"})
        assert result.is_error is False
        envelope = _envelope(result)
        assert envelope["status"] == "suppressed"
        assert envelope["reason"] == "insufficient_cohort"
        assert envelope["data"] is None
        assert "patient_count" not in _text(result)

        # A permitted cohort (4 patients, k=10 default would suppress; use a k=4 server below).
        quality = _envelope(await session.call_tool("data_quality_summary", {}))
        assert quality["status"] == "suppressed"
        assert quality["data"] is None

    _run(db, script, audit=audit)
    events = [json.loads(line) for line in audit.read_text().splitlines()]
    assert {event["decision"] for event in events} <= {"allowed", "denied", "suppressed", "error"}
    assert any(event["decision"] == "suppressed" for event in events)
    assert all("patient_id" not in line for line in audit.read_text().splitlines())


def test_protocol_evaluator_profile_needs_startup_configuration(tmp_path: Path) -> None:
    db = tmp_path / "clean.sqlite3"
    audit = tmp_path / "audit.jsonl"
    build(CLEAN, db)

    async def script(session: ClientSession) -> None:
        envelope = _envelope(await session.call_tool("count_cohort", {"disease_group": "HP"}))
        assert envelope["profile"] == "evaluator"
        assert envelope["status"] == "ok"
        assert envelope["data"]["patient_count"] == 1
        summary = _envelope(
            await session.call_tool(
                "summarize_measure", {"measure": "fvc", "visit_type": "baseline"}
            )
        )
        assert summary["data"]["minimum"] is not None
        assert summary["data"]["maximum"] is not None

    _run(db, script, "--profile", "evaluator", audit=audit)
    events = [json.loads(line) for line in audit.read_text().splitlines()]
    assert all(event["profile"] == "evaluator" for event in events)


def test_protocol_suppressed_values_absent_from_both_representations(tmp_path: Path) -> None:
    db = tmp_path / "clean.sqlite3"
    build(CLEAN, db)

    async def script(session: ClientSession) -> None:
        # HP is one patient and the 12-month interval of the clean fixture is one patient:
        # with k=10 both must be suppressed rather than released as small numbers.
        for tool, arguments in (
            ("count_cohort", {"disease_group": "HP"}),
            ("summarize_measure", {"measure": "fvc", "visit_type": "12_month"}),
            ("followup_completeness", {}),
            ("data_quality_summary", {}),
        ):
            result = await session.call_tool(tool, arguments)
            assert result.is_error is False
            envelope = result.structured_content
            assert envelope["status"] == "suppressed", (tool, envelope)
            assert envelope["data"] is None
            text = _text(result)
            # Neither representation may carry the suppressed numbers or identifiers.
            for leaked in ('"patient_count"', '"mean"', '"observed_patients"', "p01", "v01"):
                assert leaked not in text, (tool, leaked, text)

    _run(db, script)


def test_protocol_sanitizes_database_errors(tmp_path: Path) -> None:
    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"this is not a sqlite database")

    async def script(session: ClientSession) -> None:
        result = await session.call_tool("count_cohort", {})
        assert result.is_error is True
        text = " ".join(block.text for block in result.content if block.type == "text")
        assert "database is unavailable" in text
        assert str(tmp_path) not in text
        assert "Traceback" not in text

    _run(corrupt, script)
