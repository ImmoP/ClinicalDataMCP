"""MCP protocol integration: a real client session over stdio against the built server."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, stdio_client
from mcp.types import CallToolResult

from clinical_data_mcp.etl import build

CLEAN = Path(__file__).parent / "fixtures" / "clean"


def _server_params(db: Path) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "clinical_data_mcp", "serve", "--db", str(db)],
        cwd=Path(__file__).parent.parent,
    )


def _structured(result: CallToolResult) -> dict[str, object]:
    assert result.is_error is False, result.content
    assert result.structured_content is not None, "tool returned no structured content"
    return result.structured_content


def _run(db: Path, script) -> None:
    async def main() -> None:
        async with stdio_client(_server_params(db)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                await script(session)

    asyncio.run(main())


def test_stdio_session_initializes_discovers_and_calls_every_tool(tmp_path: Path) -> None:
    db = tmp_path / "clean.sqlite3"
    build(CLEAN, db)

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
            "age_min",
            "age_max",
        }
        assert count_schema.get("required", []) == []
        disease = count_schema["properties"]["disease_group"]["anyOf"]
        assert {"const": "IPF"} in disease or "IPF" in json.dumps(disease)

        summary_schema = tools["summarize_measure"].input_schema
        assert set(summary_schema["required"]) == {"measure", "visit_type"}
        assert tools["followup_completeness"].input_schema.get("required", []) == []
        assert tools["data_quality_summary"].input_schema["properties"] == {}
        for tool in tools.values():
            assert tool.annotations is not None and tool.annotations.read_only_hint is True

        cohort = _structured(await session.call_tool("count_cohort", {"disease_group": "IPF"}))
        assert cohort["patient_count"] == 2
        assert cohort["filters"] == {"disease_group": "IPF"}

        measured = _structured(
            await session.call_tool(
                "summarize_measure",
                {"measure": "fvc_percent_predicted", "visit_type": "baseline"},
            )
        )
        assert measured["unit"] == "%"
        assert measured["cohort_patients"] == 4
        assert measured["eligible_patients"] == 4
        assert measured["visits_in_scope"] == 4
        assert measured["patients_with_measurement"] == 4
        assert measured["missing_measurements"] == 0
        assert measured["mean"] == (70 + 82 + 65 + 55) / 4

        followup = _structured(await session.call_tool("followup_completeness", {}))
        assert followup["eligible_baseline_patients"] == 4
        intervals = {item["visit_type"]: item for item in followup["intervals"]}
        assert intervals["6_month"]["observed_patients"] == 1
        assert intervals["6_month"]["missing_patients"] == 3
        assert intervals["12_month"]["observed_patients"] == 1

        quality = _structured(await session.call_tool("data_quality_summary", {}))
        assert quality["patients"] == 4
        assert quality["visits"] == 6
        assert quality["observations"] == 18
        assert quality["expected_observations"] == 18
        assert quality["explicit_null_split_available"] is False

        empty = _structured(
            await session.call_tool(
                "summarize_measure",
                {"measure": "fvc", "visit_type": "12_month", "disease_group": "IPF"},
            )
        )
        assert empty["mean"] is None and empty["median"] is None

    _run(db, script)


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
        ):
            result = await session.call_tool("count_cohort", arguments)
            assert result.is_error is True, arguments
            assert result.structured_content is None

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
        for result in (unknown,):
            text = " ".join(block.text for block in result.content if block.type == "text")
            assert "Traceback" not in text and "SELECT" not in text and ".sqlite" not in text

        # The database is still intact and read-only after the injection attempts.
        cohort = _structured(await session.call_tool("count_cohort", {}))
        assert cohort["patient_count"] == 4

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
