"""Pure presentation helpers for the Streamlit result view.

No Streamlit import, no data access, no statistics: every value comes from an authorized
MCP envelope carried by :class:`~clinical_data_mcp.host.Answer`. A result whose status is
not ``ok`` produces no rows, counts or percentages, so a suppressed or denied response can
never leak a value through the presentation layer.
"""

from __future__ import annotations

from typing import Any

from clinical_data_mcp.host import Answer, Evidence

# outcome -> (kind, title, badge color). Kinds drive the neutral/colored treatment.
STATUS: dict[str, tuple[str, str, str]] = {
    "ok": ("answered", "Answered from authorized aggregates", "green"),
    "suppressed": ("withheld", "Withheld by disclosure policy", "gray"),
    "denied": ("denied", "Denied by server policy", "orange"),
    "model_unavailable": ("unavailable", "Infrastructure unavailable — local model", "red"),
    "model_error": ("failed", "Execution failure — model response unusable", "red"),
    "budget_exhausted": ("failed", "Execution stopped — tool-call budget exhausted", "red"),
    "invalid_proposal": ("failed", "Execution stopped — proposals failed validation", "red"),
}
UNKNOWN = ("failed", "Unexpected outcome", "red")

FILTER_LABELS = {
    "disease_group": "Disease group",
    "site_id": "Site",
    "sex": "Sex",
    "age_band": "Age band",
    "age_min": "Minimum age",
    "age_max": "Maximum age",
    "measure": "Measure",
    "visit_type": "Visit type",
}
VISIT_LABELS = {"baseline": "Baseline", "6_month": "6 months", "12_month": "12 months"}
MEASURE_LABELS = {
    "fvc": "FVC",
    "fvc_percent_predicted": "FVC % predicted",
    "dlco_percent_predicted": "DLCO % predicted",
}


def status(outcome: str) -> tuple[str, str, str]:
    return STATUS.get(outcome, UNKNOWN)


def count(value: int | None) -> str:
    return "not available" if value is None else str(int(value))


def number(value: float | None) -> str:
    """Display rounding only; the evidence view keeps the exact authorized value."""
    return "not available" if value is None else f"{value:.1f}"


def filters_text(filters: dict[str, Any] | None) -> str:
    filters = filters or {}
    if not filters:
        return "None (whole cohort)"
    return " · ".join(
        f"{FILTER_LABELS.get(key, key.replace('_', ' '))}: {value}"
        for key, value in filters.items()
    )


def request_rows(item: Evidence) -> list[dict[str, str]]:
    """The request the server received; never released values."""
    if not item.arguments:
        return []
    return [
        {"Requested field": FILTER_LABELS.get(key, key.replace("_", " ")), "Value": str(value)}
        for key, value in item.arguments.items()
    ]


def explanation(answer: Answer) -> str:
    """One sentence naming the state; the reason code appears here exactly once."""
    kind = status(answer.outcome)[0]
    code = answer.detail
    if kind == "answered":
        return "Released by the MCP server after the deterministic disclosure checks."
    if kind == "withheld":
        return (
            f"Reason code `{code}`. The disclosure policy withheld this result. "
            "No values are released."
        )
    if kind == "denied":
        return f"Reason code `{code}`. The server denied this request. No values are released."
    if kind == "unavailable":
        return (
            "The local model endpoint could not be reached. This is an infrastructure "
            "failure, not a statement that data are missing."
        )
    if answer.outcome == "model_error":
        return (
            "The model endpoint returned an unusable response. Execution failed; this is "
            "not a statement that data are missing."
        )
    detail = f" ({code})" if code else ""
    return (
        f"The host stopped execution{detail}. No data were queried or released by this "
        "outcome, and it is not a statement that data are missing."
    )


def summary(item: Evidence) -> dict[str, Any] | None:
    """Compact structured view of one authorized envelope, or None when not released."""
    if item.status != "ok" or not item.data:
        return None
    builder = _BUILDERS.get(item.tool)
    return builder(item.data) if builder else None


def _count_view(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "context": f"Applied filters — {filters_text(data.get('filters'))}",
        "metrics": [("Patients matching the filters", count(data.get("patient_count")))],
        "table": None,
        "progress": False,
        "notes": [],
        "alt": "Patient count for the applied cohort filters.",
    }


def _measure_view(data: dict[str, Any]) -> dict[str, Any]:
    measure = MEASURE_LABELS.get(data.get("measure", ""), str(data.get("measure")))
    visit = VISIT_LABELS.get(data.get("visit_type", ""), str(data.get("visit_type")))
    unit = data.get("unit", "")
    rows = [
        {"Denominator": "Cohort patients", "Patients": count(data.get("cohort_patients"))},
        {
            "Denominator": "Patients with this visit",
            "Patients": count(data.get("eligible_patients")),
        },
        {
            "Denominator": "Patients without this visit (not missing measurements)",
            "Patients": count(data.get("patients_without_visit")),
        },
        {"Denominator": "Visits in scope", "Patients": count(data.get("visits_in_scope"))},
        {
            "Denominator": "Patients with at least one measurement",
            "Patients": count(data.get("patients_with_measurement")),
        },
        {
            "Denominator": "Missing measurements at existing visits",
            "Patients": count(data.get("missing_measurements")),
        },
    ]
    return {
        "context": f"{measure} · {visit} · unit {unit} · {filters_text(data.get('filters'))}",
        "metrics": [
            ("Mean", f"{number(data.get('mean'))} {unit}".strip()),
            ("Median", f"{number(data.get('median'))} {unit}".strip()),
        ],
        "table": rows,
        "progress": False,
        "notes": [
            "A patient without the visit is not counted as a missing measurement; "
            "missing measurements are planned rows absent at existing visits."
        ],
        "alt": f"Mean, median and denominators for {measure} at {visit}, in {unit}.",
    }


def _followup_view(data: dict[str, Any]) -> dict[str, Any]:
    rows = [
        {
            "Interval": VISIT_LABELS.get(
                interval.get("visit_type", ""), interval.get("visit_type")
            ),
            "Observed": count(interval.get("observed_patients")),
            "Missing": count(interval.get("missing_patients")),
            "Completeness %": interval.get("completeness_percent"),
        }
        for interval in data.get("intervals") or []
    ]
    return {
        "context": (
            "Eligible baseline patients: "
            f"{count(data.get('eligible_baseline_patients'))} · Filters — "
            f"{filters_text(data.get('filters'))}"
        ),
        "metrics": [],
        "table": rows,
        "progress": True,
        "notes": [
            "Missing means the patient has no visit of that type; percentages come "
            "from the authorized response (blank when the server cannot define one)."
        ],
        "alt": "Follow-up visits observed and missing per interval, with completeness percentages.",
    }


def _quality_view(data: dict[str, Any]) -> dict[str, Any]:
    rows = [
        {
            "Visit type": VISIT_LABELS.get(row.get("visit_type", ""), row.get("visit_type")),
            "Visits": count(row.get("visits")),
            "Patients with visit": count(row.get("patients_with_visit")),
            "Patients without visit": count(row.get("patients_without_visit")),
            "Stored observations": count(row.get("stored_observations")),
            "Expected observations": count(row.get("expected_observations")),
            "Missing observations": count(row.get("missing_observations")),
        }
        for row in data.get("by_visit_type") or []
    ]
    split = (
        "available"
        if data.get("explicit_null_split_available")
        else "unavailable (the server reports a combined missing count)"
    )
    notes = [str(note) for note in data.get("notes") or []]
    notes.append(f"Explicit null versus absent source record: {split}.")
    return {
        "context": "Whole synthetic dataset · no filters",
        "metrics": [
            ("Patients", count(data.get("patients"))),
            ("Sites", count(data.get("sites"))),
            ("Visits", count(data.get("visits"))),
            ("Stored observations", count(data.get("observations"))),
            ("Expected observations", count(data.get("expected_observations"))),
            (
                "Missing at existing visits",
                count(data.get("missing_observations_at_existing_visits")),
            ),
        ],
        "table": rows,
        "progress": False,
        "notes": notes,
        "alt": "Dataset completeness: expected versus stored observations by visit type.",
    }


_BUILDERS = {
    "count_cohort": _count_view,
    "summarize_measure": _measure_view,
    "followup_completeness": _followup_view,
    "data_quality_summary": _quality_view,
}
