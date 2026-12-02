"""Read-only MCP server: four aggregate tools behind a deterministic policy and audit log.

Every ``tools/call`` runs the same path: a wire-layer guard validates the request shape, the
tool body queries the read-only database, the policy decides whether the numbers may be
released, and one audit record is written before the result leaves the process. The
authorization authority is :mod:`clinical_data_mcp.policy` (static tables), never the live MCP
tool registry.

Synthetic data only. Not approved for real clinical data. Not a production disclosure-control
system.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from clinical_data_mcp import __version__, research
from clinical_data_mcp.audit import AuditError, AuditLog, new_event
from clinical_data_mcp.policy import POLICY_VERSION, Policy, PolicyError, validate_min_cohort
from clinical_data_mcp.research import InvalidArgument, open_database

logger = logging.getLogger(__name__)

READ_ONLY = ToolAnnotations(read_only_hint=True)

DiseaseGroup = Literal["IPF", "SSc-ILD", "HP", "other ILD"]
Sex = Literal["female", "male"]
Measure = Literal["fvc", "fvc_percent_predicted", "dlco_percent_predicted"]
VisitType = Literal["baseline", "6_month", "12_month"]
AgeBand = Literal["18-39", "40-59", "60-74", "75-110"]


def _request_id(ctx: Context) -> str:
    try:
        return str(ctx.request_id)
    except Exception:  # pragma: no cover - the id is best effort, never a result
        return "unknown"


def _safe_result(reason: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=f"request denied ({reason})")], is_error=True
    )


# Messages this server produced deliberately; already free of caller-supplied text.
SAFE_MESSAGES = frozenset({"database is unavailable", "audit unavailable", "invalid argument"})


def _sanitized_reason(text: str) -> str | None:
    """Classify an SDK-generated error; ``None`` means the message is already safe."""
    if text.startswith("Unknown tool"):
        return "unknown_tool"
    prefix = "Error executing tool "
    if not text.startswith(prefix):
        return None
    _, _, detail = text.partition(": ")
    if detail.startswith("request denied (") or detail in SAFE_MESSAGES:
        return None
    return "invalid_argument"


def _safe_wire_result(reason: str) -> dict[str, Any]:
    """The same refusal in the SDK's internal wire shape, which middleware returns."""
    return CallToolResult(
        content=[TextContent(type="text", text=f"request denied ({reason})")], is_error=True
    ).model_dump(by_alias=True, mode="json", exclude_none=True)


class ClinicalServer(MCPServer):
    """MCPServer with an explicit tool allow-list, a policy and an audit sink."""

    def __init__(self, db_path: Path, policy: Policy, audit: AuditLog) -> None:
        super().__init__(
            name="clinical-data-mcp",
            version=__version__,
            instructions=(
                "Read-only aggregate tools over synthetic interstitial lung disease data. "
                "Results may be suppressed by policy. Synthetic data only; not clinical advice."
            ),
        )
        self.db_path = db_path
        self.policy = policy
        self.audit = audit
        self.middleware.append(self._wire_guard)
        self.tool(name="count_cohort", annotations=READ_ONLY)(self.count_cohort)
        self.tool(name="summarize_measure", annotations=READ_ONLY)(self.summarize_measure)
        self.tool(name="followup_completeness", annotations=READ_ONLY)(self.followup_completeness)
        self.tool(name="data_quality_summary", annotations=READ_ONLY)(self.data_quality_summary)

    # -- audit ---------------------------------------------------------------

    def _audit(self, tool: str, ctx: Any, decision: str, reason: str, started: float) -> None:
        request_id = "unknown"
        try:
            request_id = str(ctx.request_id)
        except Exception:  # pragma: no cover - the id is best effort, never a result
            pass
        self.audit.write(
            new_event(
                request_id=request_id,
                tool=tool,
                profile=self.policy.profile,
                policy_version=POLICY_VERSION,
                decision=decision,
                reason=reason,
                duration_ms=(time.perf_counter() - started) * 1000,
            )
        )

    def _audit_soft(self, tool: str, ctx: Any, decision: str, reason: str, started: float) -> None:
        """Audit a refusal; a broken log must not turn a denial into a different failure."""
        try:
            self._audit(tool, ctx, decision, reason, started)
        except AuditError:
            logger.error("audit write failed for %s (%s)", tool, decision)

    # -- wire guard ----------------------------------------------------------

    async def _wire_guard(self, ctx: Any, call_next: Any) -> Any:
        """Reject malformed requests and sanitize SDK-level failures before the client sees them.

        The SDK validates arguments itself and echoes the offending value in its error text,
        and it converts exceptions after middleware runs. Both are handled here.
        """
        if ctx.method != "tools/call" or not isinstance(ctx.params, dict):
            return await call_next(ctx)
        tool = ctx.params.get("name")
        arguments = ctx.params.get("arguments") or {}
        started = time.perf_counter()
        try:
            if not isinstance(tool, str) or not isinstance(arguments, dict):
                raise PolicyError("malformed_request")
            self.policy.check_arguments(tool, arguments)
        except PolicyError as exc:
            self._audit_soft(str(tool), ctx, "denied", exc.code, started)
            return _safe_result(exc.code)

        result = await call_next(ctx)
        if isinstance(result, dict) and result.get("isError"):
            text = " ".join(
                block.get("text", "")
                for block in result.get("content") or []
                if isinstance(block, dict)
            )
            reason = _sanitized_reason(text)
            if reason is not None:
                # The SDK's own rejection echoes the caller's value; replace it.
                self._audit_soft(str(tool), ctx, "denied", reason, started)
                return _safe_wire_result(reason)
        return result

    # -- shared execution path ----------------------------------------------

    def _execute(
        self,
        tool: str,
        ctx: Context,
        arguments: dict[str, object],
        query: Callable[[sqlite3.Connection], dict[str, Any]],
    ) -> dict[str, Any]:
        """The one path from a tool call to a result: allow-list, query, disclosure, audit.

        The check runs here as well as in the wire guard, because an in-process caller can
        reach a tool without traversing middleware. Neither copy uses the live registry.
        """
        started = time.perf_counter()
        try:
            self.policy.check_arguments(tool, arguments)
        except PolicyError as exc:
            self._audit_soft(tool, ctx, "denied", exc.code, started)
            raise ToolError(f"request denied ({exc.code})") from None
        try:
            with open_database(self.db_path) as connection:
                payload = query(connection)
        except InvalidArgument:
            self._audit_soft(tool, ctx, "denied", "invalid_argument", started)
            raise ToolError("invalid argument") from None
        except (sqlite3.Error, OSError):
            self._audit_soft(tool, ctx, "error", "database_unavailable", started)
            raise ToolError("database is unavailable") from None

        envelope = self.policy.release(tool, payload)
        decision = "allowed" if envelope["status"] == "ok" else "suppressed"
        try:
            self._audit(tool, ctx, decision, envelope["reason"] or "ok", started)
        except AuditError:
            # Fail closed: a restricted result is never released un-audited.
            raise ToolError("audit unavailable") from None
        return envelope

    # -- tools ---------------------------------------------------------------

    def count_cohort(
        self,
        ctx: Context,
        disease_group: DiseaseGroup | None = None,
        site_id: str | None = None,
        sex: Sex | None = None,
        age_band: AgeBand | None = None,
    ) -> dict[str, Any]:
        """Count distinct patients matching optional demographic filters."""
        filters = research.Filters(
            disease_group=disease_group, site_id=site_id, sex=sex, age_band=age_band
        )
        arguments = {
            name: value
            for name, value in (
                ("disease_group", disease_group),
                ("site_id", site_id),
                ("sex", sex),
                ("age_band", age_band),
            )
            if value is not None
        }
        return self._execute(
            "count_cohort", ctx, arguments, lambda c: research.count_cohort(c, filters)
        )

    def summarize_measure(
        self,
        ctx: Context,
        measure: Measure,
        visit_type: VisitType,
        disease_group: DiseaseGroup | None = None,
        site_id: str | None = None,
        age_band: AgeBand | None = None,
    ) -> dict[str, Any]:
        """Summarize one measure at one visit type, with explicit denominators.

        `cohort_patients` match the filters; `eligible_patients` have a visit of the
        requested type; patients without that visit are counted in `patients_without_visit`,
        never as missing measurements. Statistics are null when no value exists.
        """
        filters = research.Filters(disease_group=disease_group, site_id=site_id, age_band=age_band)
        arguments = {
            name: value
            for name, value in (
                ("measure", measure),
                ("visit_type", visit_type),
                ("disease_group", disease_group),
                ("site_id", site_id),
                ("age_band", age_band),
            )
            if value is not None
        }
        return self._execute(
            "summarize_measure",
            ctx,
            arguments,
            lambda c: research.summarize_measure(
                c, filters, measure=measure, visit_type=visit_type
            ),
        )

    def followup_completeness(
        self,
        ctx: Context,
        disease_group: DiseaseGroup | None = None,
        site_id: str | None = None,
        age_band: AgeBand | None = None,
    ) -> dict[str, Any]:
        """Follow-up attendance for the filtered baseline cohort at 6 and 12 months."""
        filters = research.Filters(disease_group=disease_group, site_id=site_id, age_band=age_band)
        arguments = {
            name: value
            for name, value in (
                ("disease_group", disease_group),
                ("site_id", site_id),
                ("age_band", age_band),
            )
            if value is not None
        }
        return self._execute(
            "followup_completeness",
            ctx,
            arguments,
            lambda c: research.followup_completeness(c, filters),
        )

    def data_quality_summary(self, ctx: Context) -> dict[str, Any]:
        """Aggregate completeness: visits, expected and stored observations.

        Explicit nulls and absent source records were both discarded by the ETL, so the
        database holds only a combined missing count.
        """
        return self._execute(
            "data_quality_summary", ctx, {}, lambda c: research.data_quality_summary(c)
        )


@dataclass(frozen=True)
class Settings:
    """Trusted startup configuration. Not reachable from any MCP request."""

    db_path: Path
    policy: Policy
    audit: AuditLog


def settings_from_cli(
    db_path: str | Path,
    profile: str = "restricted",
    min_cohort: int = 10,
    audit_path: str | Path = "data/build/audit.jsonl",
) -> Settings:
    """Build validated settings; an invalid profile or threshold refuses to start."""
    try:
        policy = Policy(profile=profile, min_cohort=validate_min_cohort(min_cohort))
    except PolicyError as exc:
        raise SystemExit(f"error: invalid configuration ({exc.code})") from None
    audit = Path(audit_path)
    try:
        audit.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise SystemExit("error: audit log directory is not writable") from None
    return Settings(Path(db_path), policy, AuditLog(audit))


def build_server(settings: Settings) -> ClinicalServer:
    if not settings.db_path.is_file():
        raise FileNotFoundError("database not found")
    return ClinicalServer(settings.db_path, settings.policy, settings.audit)


def main(settings: Settings) -> int:
    """Log to stderr and serve MCP over stdio until stdin closes."""
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        app = build_server(settings)
    except FileNotFoundError:
        print("error: database not found", file=sys.stderr)
        return 2
    logger.info(
        "serving profile=%s minimum_cohort=%d policy=%s",
        settings.policy.profile,
        settings.policy.min_cohort,
        POLICY_VERSION,
    )
    app.run("stdio")
    return 0
