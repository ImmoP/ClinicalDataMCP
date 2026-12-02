"""Read-only MCP server over the synthetic clinical database (stdio transport).

Startup is deliberately boring: the database path is fixed by the operator on the command
line, never by the model. Every tool opens its own ``mode=ro`` connection, runs one of the
predefined statements in :mod:`clinical_data_mcp.research`, and returns aggregates only.

M2 scope: four typed, deterministic tools. Small-cohort suppression, authorization and audit
logging are M3; they hook in at :class:`ArgumentPolicy`, the single middleware every tool call
passes through before a result is released.

This server handles synthetic data only. It is not approved for real clinical data.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
from functools import wraps
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from clinical_data_mcp import __version__, research
from clinical_data_mcp.research import (
    CountCohortResult,
    DataQualitySummaryResult,
    Filters,
    FollowupCompletenessResult,
    InvalidArgument,
    MeasureSummaryResult,
    open_database,
)

logger = logging.getLogger(__name__)

READ_ONLY = ToolAnnotations(read_only_hint=True)

DiseaseGroup = Literal["IPF", "SSc-ILD", "HP", "other ILD"]
Sex = Literal["female", "male"]
Measure = Literal["fvc", "fvc_percent_predicted", "dlco_percent_predicted"]
VisitType = Literal["baseline", "6_month", "12_month"]
Age = Annotated[int, Field(ge=18, le=110)]


class ArgumentPolicy:
    """First choke point for every tool call: argument allow-list now, policy later.

    Rejects arguments the tool did not declare, so a caller cannot smuggle extra keys past
    the published input schema. M3 adds cohort suppression, authorization and audit records
    here, where the result is still in hand and nothing has been released.
    """

    def __init__(self, app: MCPServer) -> None:
        self._app = app
        self._allowed: dict[str, set[str]] | None = None

    async def _allowed_arguments(self) -> dict[str, set[str]]:
        if self._allowed is None:
            self._allowed = {
                tool.name: set((tool.input_schema.get("properties") or {}).keys())
                for tool in await self._app.list_tools()
            }
        return self._allowed

    async def __call__(self, ctx: Any, call_next: Any) -> Any:
        if ctx.method == "tools/call" and isinstance(ctx.params, dict):
            name = ctx.params.get("name")
            arguments = ctx.params.get("arguments") or {}
            allowed = (await self._allowed_arguments()).get(name)
            if allowed is not None and isinstance(arguments, dict):
                unknown = sorted(set(arguments) - allowed)
                if unknown:
                    return CallToolResult(
                        content=[
                            TextContent(
                                type="text",
                                text=f"unsupported argument(s) for {name}: {', '.join(unknown)}",
                            )
                        ],
                        is_error=True,
                    )
        return await call_next(ctx)


def _guarded(fn):
    """Map expected failures to a bare ``ToolError``: no SQL, paths or tracebacks."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except InvalidArgument as exc:
            raise ToolError(f"invalid argument: {exc}") from exc
        except (sqlite3.Error, OSError):
            raise ToolError("database is unavailable") from None

    return wrapper


def _filters(**kwargs: Any) -> Filters:
    """Build validated filters; a cross-field violation is the caller's mistake."""
    try:
        return Filters(**kwargs)
    except InvalidArgument as exc:
        raise ToolError(f"invalid argument: {exc}") from exc


def build_server(db_path: str | Path) -> MCPServer:
    """Build the MCP server bound to a fixed, trusted database path."""
    database = Path(db_path)
    if not database.is_file():
        raise FileNotFoundError(f"database not found: {database}")
    app: MCPServer = MCPServer(
        name="clinical-data-mcp",
        version=__version__,
        instructions=(
            "Read-only aggregate tools over synthetic interstitial lung disease data. "
            "Synthetic data only; not for real patient data and not clinical advice."
        ),
    )
    app.middleware.append(ArgumentPolicy(app))

    def run(fn):
        @_guarded
        def call(**kwargs):
            with open_database(database) as connection:
                return fn(connection, **kwargs)

        return call

    @app.tool(annotations=READ_ONLY)
    def count_cohort(
        disease_group: DiseaseGroup | None = None,
        site_id: str | None = None,
        sex: Sex | None = None,
        age_min: Age | None = None,
        age_max: Age | None = None,
    ) -> CountCohortResult:
        """Count distinct patients matching optional demographic filters."""
        filters = _filters(
            disease_group=disease_group, site_id=site_id, sex=sex, age_min=age_min, age_max=age_max
        )
        return run(research.count_cohort)(filters=filters)

    @app.tool(annotations=READ_ONLY)
    def summarize_measure(
        measure: Measure,
        visit_type: VisitType,
        disease_group: DiseaseGroup | None = None,
        site_id: str | None = None,
    ) -> MeasureSummaryResult:
        """Summarize one measurement at one visit type over the filtered cohort.

        Denominators: `cohort_patients` match the filters; `eligible_patients` have a visit
        of the requested type; `missing_measurements` counts visits of that type with no
        stored row. Patients with no visit of that type are reported separately in
        `patients_without_visit`, never as missing measurements. Statistics are null when
        no values exist.
        """
        filters = _filters(disease_group=disease_group, site_id=site_id)
        return run(research.summarize_measure)(
            filters=filters, measure=measure, visit_type=visit_type
        )

    @app.tool(annotations=READ_ONLY)
    def followup_completeness(
        disease_group: DiseaseGroup | None = None,
        site_id: str | None = None,
    ) -> FollowupCompletenessResult:
        """Follow-up attendance for the filtered baseline cohort at 6 and 12 months.

        `eligible_baseline_patients` match the filters and have a baseline visit. Each
        interval reports patients observed, patients missing, and completeness as observed
        over eligible; completeness is null when the eligible cohort is empty.
        """
        filters = _filters(disease_group=disease_group, site_id=site_id)
        return run(research.followup_completeness)(filters=filters)

    @app.tool(annotations=READ_ONLY)
    def data_quality_summary() -> DataQualitySummaryResult:
        """Aggregate completeness of the database: visits, stored and expected observations.

        Explicit nulls and absent source records were both discarded by the ETL, so the
        database stores only a combined missing count and cannot split them.
        """
        return run(research.data_quality_summary)()

    return app


def main(db_path: str | Path) -> int:
    """Configure stderr logging and serve MCP over stdio until stdin closes."""
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        app = build_server(db_path)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    logger.info("serving read-only tools over stdio")
    app.run("stdio")
    return 0
