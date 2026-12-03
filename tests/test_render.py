"""Regression tests for the deterministic portfolio renderer."""

from __future__ import annotations

from clinical_data_mcp.host import Answer, Evidence
from clinical_data_mcp.render import INFRASTRUCTURE_OUTCOMES, SYNTHETIC_NOTICE, render_deterministic


def _answer(
    evidence: list[Evidence], outcome: str = "ok", detail: str | None = None, prose: str = ""
) -> Answer:
    return Answer(question="q?", evidence=evidence, prose=prose, outcome=outcome, detail=detail)


def test_constants() -> None:
    assert SYNTHETIC_NOTICE == "Synthetic data only. Not medical advice. Not clinical validation."
    assert INFRASTRUCTURE_OUTCOMES == frozenset({"model_unavailable", "model_error"})


def test_count_cohort_ok() -> None:
    item = Evidence(
        tool="count_cohort",
        arguments={},
        status="ok",
        reason=None,
        data={"patient_count": 500, "filters": {}},
    )
    out = render_deterministic(_answer([item]))
    assert "patient_count=500" in out
    assert "filters: none" in out
    assert SYNTHETIC_NOTICE in out
    assert "Outcome: ok" in out


def test_summarize_measure_ok_with_stats() -> None:
    data = {
        "measure": "hemoglobin",
        "visit_type": "baseline",
        "unit": "g/dL",
        "cohort_patients": 90,
        "eligible_patients": 80,
        "patients_without_visit": 10,
        "visits_in_scope": 80,
        "patients_with_measurement": 75,
        "missing_measurements": 5,
        "mean": 13.2,
        "median": 13.1,
        "filters": {"site_id": "S1"},
    }
    out = render_deterministic(
        _answer([Evidence("summarize_measure", {"visit_type": "baseline"}, "ok", None, data)])
    )
    assert "cohort_patients=90" in out
    assert "eligible_patients=80" in out
    assert "patients_without_visit=10 (not counted as missing measurements)" in out
    assert "visits_in_scope=80" in out
    assert "patients_with_measurement=75" in out
    assert "missing_measurements=5" in out
    assert "mean=13.2 g/dL" in out
    assert "median=13.1 g/dL" in out
    assert "site_id=S1" in out


def test_summarize_measure_missing_stats_say_not_available() -> None:
    data = {
        "measure": "hemoglobin",
        "visit_type": "baseline",
        "unit": "g/dL",
        "cohort_patients": 12,
        "eligible_patients": 0,
        "patients_without_visit": 12,
        "visits_in_scope": 0,
        "patients_with_measurement": 0,
        "missing_measurements": 0,
        "mean": None,
        "median": None,
        "filters": {},
    }
    out = render_deterministic(_answer([Evidence("summarize_measure", {}, "ok", None, data)]))
    assert "mean not available" in out
    assert "median not available" in out
    assert "g/dL" in out  # unit still stated from data, but no invented numbers


def test_followup_completeness_ok_including_null_percent() -> None:
    data = {
        "eligible_baseline_patients": 40,
        "intervals": [
            {
                "visit_type": "week_1",
                "observed_patients": 35,
                "missing_patients": 5,
                "completeness_percent": 88.0,
            },
            {
                "visit_type": "week_4",
                "observed_patients": 0,
                "missing_patients": 0,
                "completeness_percent": None,
            },
        ],
        "filters": {},
    }
    out = render_deterministic(_answer([Evidence("followup_completeness", {}, "ok", None, data)]))
    assert "eligible_baseline_patients=40" in out
    assert "week_1: observed=35, missing=5, completeness=88.0%" in out
    assert "week_4: observed=0, missing=0, completeness percentage not defined" in out


def test_data_quality_summary_ok() -> None:
    data = {
        "patients": 500,
        "sites": 4,
        "visits": 3000,
        "observations": 9000,
        "expected_observations": 9500,
        "missing_observations_at_existing_visits": 500,
    }
    out = render_deterministic(_answer([Evidence("data_quality_summary", {}, "ok", None, data)]))
    assert "patients=500, sites=4, visits=3000, observations=9000" in out
    assert "expected_observations=9500" in out
    assert "missing_observations_at_existing_visits=500" in out
    assert "Explicit nulls and absent source records cannot be separated." in out


def test_suppressed_releases_no_values() -> None:
    out = render_deterministic(
        _answer(
            [Evidence("count_cohort", {"site_id": "S1"}, "suppressed", "insufficient_cohort", None)]
        )
    )
    assert "suppressed by the disclosure policy" in out
    assert "(reason: insufficient_cohort)" in out
    assert "No values are released." in out
    assert "patient_count=" not in out


def test_denied_releases_no_values() -> None:
    out = render_deterministic(
        _answer([Evidence("summarize_measure", {}, "denied", "not_authorized_for_profile", None)])
    )
    assert "refused by the server" in out
    assert "(reason: not_authorized_for_profile)" in out
    assert "No values are released." in out


def test_model_unavailable_is_infrastructure_not_missing_data() -> None:
    out = render_deterministic(
        _answer([], outcome="model_unavailable", detail="connection refused")
    )
    assert "model_unavailable is an infrastructure/execution failure: connection refused" in out
    assert "not a statement that data are missing" in out


def test_budget_exhausted_is_host_stop_not_missing_data() -> None:
    out = render_deterministic(_answer([], outcome="budget_exhausted", detail="6 tool calls"))
    assert "stopped by the host (budget_exhausted)" in out
    assert "not missing data" in out


def test_ok_without_evidence_is_not_a_zero_result() -> None:
    out = render_deterministic(_answer([]))
    assert (
        "No tool call was made, so no authorized evidence exists; this is not a zero result." in out
    )
    assert "patient_count=" not in out


def test_prose_never_emitted() -> None:
    marker = "PROSE-MARKER-XYZ-12345"
    out = render_deterministic(
        _answer(
            [Evidence("count_cohort", {}, "ok", None, {"patient_count": 7, "filters": {}})],
            prose=f"The mean is 42 {marker}.",
        )
    )
    assert marker not in out
    assert "42" not in out
    assert SYNTHETIC_NOTICE in out


def test_rendering_is_deterministic() -> None:
    answer = _answer(
        [
            Evidence(
                "summarize_measure",
                {"visit_type": "baseline"},
                "ok",
                None,
                {
                    "measure": "hgb",
                    "visit_type": "baseline",
                    "unit": "g/dL",
                    "cohort_patients": 1,
                    "eligible_patients": 2,
                    "patients_without_visit": 3,
                    "visits_in_scope": 4,
                    "patients_with_measurement": 5,
                    "missing_measurements": 6,
                    "mean": 1.5,
                    "median": 2.5,
                    "filters": {},
                },
            ),
            Evidence("count_cohort", {}, "suppressed", "insufficient_cohort", None),
        ],
        prose="irrelevant prose",
    )
    assert render_deterministic(answer) == render_deterministic(answer)
