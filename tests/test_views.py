"""Pure presentation tests: no Streamlit, no data access, no invented statistics."""

from __future__ import annotations

from clinical_data_mcp.host import Answer, Evidence
from clinical_data_mcp.views import (
    STATUS,
    explanation,
    filters_text,
    number,
    request_rows,
    status,
    summary,
)

COUNT = {"patient_count": 3, "filters": {"disease_group": "IPF"}}
MEASURE = {
    "measure": "fvc_percent_predicted",
    "visit_type": "6_month",
    "unit": "%",
    "cohort_patients": 90,
    "eligible_patients": 80,
    "patients_without_visit": 10,
    "visits_in_scope": 80,
    "patients_with_measurement": 75,
    "missing_measurements": 5,
    "mean": 71.234,
    "median": 70.0,
    "filters": {},
}
FOLLOWUP = {
    "eligible_baseline_patients": 40,
    "intervals": [
        {
            "visit_type": "6_month",
            "observed_patients": 35,
            "missing_patients": 5,
            "completeness_percent": 87.5,
        },
        {
            "visit_type": "12_month",
            "observed_patients": 0,
            "missing_patients": 40,
            "completeness_percent": None,
        },
    ],
    "filters": {},
}
QUALITY = {
    "patients": 500,
    "sites": 3,
    "visits": 1350,
    "observations": 3754,
    "expected_observations": 4050,
    "missing_observations_at_existing_visits": 296,
    "stored_observations_by_measure": {"fvc": 1000},
    "patients_with_measure": {"fvc": 500},
    "by_visit_type": [
        {
            "visit_type": "baseline",
            "visits": 500,
            "patients_with_visit": 500,
            "patients_without_visit": 0,
            "expected_observations": 1500,
            "stored_observations": 1400,
            "missing_observations": 100,
        }
    ],
    "explicit_null_split_available": False,
    "notes": ["Explicit nulls and absent records were both discarded during ETL."],
}


def _ok(tool: str, data: dict) -> Evidence:
    return Evidence(tool, {}, "ok", None, data)


def test_status_covers_every_outcome_kind() -> None:
    kinds = {outcome: status(outcome)[0] for outcome in STATUS}
    assert kinds["ok"] == "answered"
    assert kinds["suppressed"] == "withheld"
    assert kinds["denied"] == "denied"
    assert kinds["model_unavailable"] == "unavailable"
    assert kinds["model_error"] == "failed"
    assert status("something_new")[0] == "failed"
    # A withheld result is visually neutral, never an error color.
    assert status("suppressed")[2] == "gray"
    assert status("denied")[2] != status("suppressed")[2]


def test_number_rounds_for_display_and_names_missing() -> None:
    assert number(71.234) == "71.2"
    assert number(70) == "70.0"
    assert number(None) == "not available"


def test_filters_text_reads_only_applied_filters() -> None:
    assert filters_text({}) == "None (whole cohort)"
    assert filters_text({"disease_group": "IPF", "age_band": "60-74"}) == (
        "Disease group: IPF · Age band: 60-74"
    )


def test_request_rows_are_the_request_not_released_data() -> None:
    item = Evidence(
        "count_cohort", {"disease_group": "IPF"}, "suppressed", "insufficient_cohort", None
    )
    assert request_rows(item)[0]["Value"] == "IPF"


def test_explanation_names_each_state_once() -> None:
    assert "No values are released" in explanation(
        Answer("q", outcome="suppressed", detail="small_cell")
    )
    assert "denied" in explanation(Answer("q", outcome="denied", detail="invalid_argument"))
    unavailable = explanation(Answer("q", outcome="model_unavailable"))
    assert (
        "infrastructure" in unavailable and "not a statement that data are missing" in unavailable
    )
    stopped = explanation(Answer("q", outcome="budget_exhausted", detail="stopped after 6 calls"))
    assert "not a statement that data are missing" in stopped


def test_suppressed_and_denied_evidence_builds_no_view() -> None:
    for status_name in ("suppressed", "denied", "error"):
        item = Evidence("count_cohort", {"disease_group": "HP"}, status_name, "small_cell", None)
        assert summary(item) is None


def test_count_view_shows_the_authorized_value_and_filters() -> None:
    view = summary(_ok("count_cohort", COUNT))
    assert view["metrics"] == [("Patients matching the filters", "3")]
    assert "Disease group: IPF" in view["context"]


def test_measure_view_separates_without_visit_from_missing_measurements() -> None:
    view = summary(_ok("summarize_measure", MEASURE))
    labels = {row["Denominator"]: row["Patients"] for row in view["table"]}
    assert labels["Patients without this visit (not missing measurements)"] == "10"
    assert labels["Missing measurements at existing visits"] == "5"
    assert ("Mean", "71.2 %") in view["metrics"]
    assert ("Median", "70.0 %") in view["metrics"]
    assert "FVC % predicted" in view["context"] and "6 months" in view["context"]


def test_measure_view_missing_stats_are_named_not_zero() -> None:
    data = {**MEASURE, "mean": None, "median": None}
    view = summary(_ok("summarize_measure", data))
    assert ("Mean", "not available %") in view["metrics"]


def test_followup_view_keeps_undefined_percent_empty() -> None:
    view = summary(_ok("followup_completeness", FOLLOWUP))
    assert view["table"][0]["Completeness %"] == 87.5
    assert view["table"][1]["Completeness %"] is None
    assert view["table"][1]["Missing"] == "40"
    assert view["progress"] is True


def test_quality_view_labels_expected_and_provenance() -> None:
    view = summary(_ok("data_quality_summary", QUALITY))
    metrics = dict(view["metrics"])
    assert metrics["Stored observations"] == "3754"
    assert metrics["Expected observations"] == "4050"
    assert view["table"][0]["Visit type"] == "Baseline"
    assert any("unavailable" in note for note in view["notes"])
    assert any("Explicit nulls" in note for note in view["notes"])
