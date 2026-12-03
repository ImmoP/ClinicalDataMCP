"""Deterministic plain-text rendering of host answers for the portfolio UI.

Pure function over the MCP evidence envelope: only fields returned by the
server are printed, units are preserved, and the model's prose is excluded.
"""

from __future__ import annotations

from clinical_data_mcp.host import Answer, Evidence

SYNTHETIC_NOTICE = "Synthetic data only. Not medical advice. Not clinical validation."
INFRASTRUCTURE_OUTCOMES = frozenset({"model_unavailable", "model_error"})


def _filters(data: dict[str, object]) -> str:
    filters = data.get("filters") or {}
    if not filters:
        return "none"
    return ", ".join(f"{key}={value}" for key, value in filters.items())


def _ok_paragraph(item: Evidence) -> str:
    data = item.data or {}
    tool = item.tool
    if tool == "count_cohort":
        return f"{tool} (filters: {_filters(data)}): patient_count={data['patient_count']}."
    if tool == "summarize_measure":
        line = (
            f"{tool} (filters: {_filters(data)}): "
            f"cohort_patients={data['cohort_patients']}, "
            f"eligible_patients={data['eligible_patients']}, "
            f"patients_without_visit={data['patients_without_visit']} "
            f"(not counted as missing measurements), "
            f"visits_in_scope={data['visits_in_scope']}, "
            f"patients_with_measurement={data['patients_with_measurement']}, "
            f"missing_measurements={data['missing_measurements']}."
        )
        stats = []
        for key in ("mean", "median"):
            value = data.get(key)
            if value is None:
                # The unit is preserved even when the statistic is absent, as views.py does.
                stats.append(f"{key} not available {data['unit']}".rstrip())
            else:
                stats.append(f"{key}={round(value, 3)} {data['unit']}")
        line += " " + ", ".join(stats) + "."
        return line
    if tool == "followup_completeness":
        line = (
            f"{tool} (filters: {_filters(data)}): "
            f"eligible_baseline_patients={data['eligible_baseline_patients']}."
        )
        for interval in data["intervals"]:
            pct = interval["completeness_percent"]
            pct_text = (
                "completeness percentage not defined" if pct is None else f"completeness={pct}%"
            )
            line += (
                f" {interval['visit_type']}: observed={interval['observed_patients']}, "
                f"missing={interval['missing_patients']}, {pct_text}."
            )
        return line
    if tool == "data_quality_summary":
        line = (
            f"{tool}: patients={data['patients']}, sites={data['sites']}, "
            f"visits={data['visits']}, observations={data['observations']}, "
            f"expected_observations={data['expected_observations']}, "
            f"missing_observations_at_existing_visits="
            f"{data['missing_observations_at_existing_visits']}."
        )
        line += " Explicit nulls and absent source records cannot be separated."
        return line
    return f"{tool} (filters: {_filters(data)}): ok."


def render_deterministic(answer: Answer) -> str:
    """Render outcome, detail and MCP evidence only; never the model's prose."""
    lines: list[str] = []
    if answer.evidence:
        for item in answer.evidence:
            if item.status == "suppressed":
                lines.append(
                    f"{item.tool}: suppressed by the disclosure policy "
                    f"(reason: {item.reason}). No values are released."
                )
            elif item.status == "denied":
                lines.append(
                    f"{item.tool}: refused by the server "
                    f"(reason: {item.reason}). No values are released."
                )
            elif item.status == "ok":
                lines.append(_ok_paragraph(item))
            else:
                lines.append(f"{item.tool}: status={item.status} reason={item.reason}.")
        lines.append("")
    if not answer.evidence and answer.outcome == "ok":
        lines.append(
            "No tool call was made, so no authorized evidence exists; this is not a zero result."
        )
        lines.append("")
    if answer.outcome in INFRASTRUCTURE_OUTCOMES:
        lines.append(
            f"{answer.outcome} is an infrastructure/execution failure"
            + (f": {answer.detail}" if answer.detail else "")
            + ". This is not a statement that data are missing."
        )
        lines.append("")
    elif answer.outcome in ("budget_exhausted", "invalid_proposal"):
        lines.append(
            f"Execution was stopped by the host ({answer.outcome})"
            + (f": {answer.detail}" if answer.detail else "")
            + ". This is not missing data."
        )
        lines.append("")
    lines.append(f"Outcome: {answer.outcome}" + (f" ({answer.detail})" if answer.detail else ""))
    lines.append("")
    lines.append(SYNTHETIC_NOTICE)
    return "\n".join(lines)
