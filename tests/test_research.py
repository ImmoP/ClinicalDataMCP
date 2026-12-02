"""Aggregate research queries against a hand-computed fixture.

Expectations are calculated by hand from tests/fixtures/research/, not by re-running similar
SQL, so a query bug cannot make the test agree with itself.
"""

from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path

import pytest

from clinical_data_mcp.etl import build
from clinical_data_mcp.research import (
    Filters,
    InvalidArgument,
    count_cohort,
    data_quality_summary,
    followup_completeness,
    open_database,
    summarize_measure,
)

FIXTURE = Path(__file__).parent / "fixtures" / "research"


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "research.sqlite3"
    build(FIXTURE, path)
    return path


def test_count_cohort_distinct_patients_and_filters(db: Path) -> None:
    with open_database(db) as connection:
        assert count_cohort(connection, Filters())["patient_count"] == 5
        assert count_cohort(connection, Filters(disease_group="IPF"))["patient_count"] == 3
        assert count_cohort(connection, Filters(disease_group="SSc-ILD"))["patient_count"] == 1
        assert count_cohort(connection, Filters(site_id="s02"))["patient_count"] == 3
        assert count_cohort(connection, Filters(sex="female"))["patient_count"] == 2
        assert count_cohort(connection, Filters(age_min=70))["patient_count"] == 2
        assert count_cohort(connection, Filters(age_min=65, age_max=72))["patient_count"] == 3
        assert (
            count_cohort(connection, Filters(disease_group="IPF", site_id="s01"))["patient_count"]
            == 2
        )
        empty = count_cohort(connection, Filters(disease_group="HP", site_id="s01"))
        assert empty["patient_count"] == 0
        assert empty["filters"] == {"disease_group": "HP", "site_id": "s01"}


def test_patients_counted_once_despite_multiple_visits(db: Path) -> None:
    # p01 has 3 visits and p05 has 2; a join that multiplies rows must not inflate the count.
    with open_database(db) as connection:
        assert count_cohort(connection, Filters(disease_group="IPF"))["patient_count"] == 3


def test_summarize_fvc_baseline_aggregates(db: Path) -> None:
    with open_database(db) as connection:
        result = summarize_measure(connection, Filters(), "fvc", "baseline")

    assert result["unit"] == "L"
    assert result["cohort_patients"] == 5
    assert result["eligible_patients"] == 5
    assert result["patients_without_visit"] == 0
    assert result["visits_in_scope"] == 5
    assert result["patients_with_measurement"] == 5
    assert result["missing_measurements"] == 0
    assert result["mean"] == pytest.approx(2.48)  # (2.5 + 3.1 + 2.1 + 1.9 + 2.8) / 5
    assert result["median"] == pytest.approx(2.5)
    assert result["minimum"] == pytest.approx(1.9)
    assert result["maximum"] == pytest.approx(3.1)


def test_summarize_separates_missing_visits_from_missing_measurements(db: Path) -> None:
    with open_database(db) as connection:
        result = summarize_measure(connection, Filters(), "fvc", "6_month")

    # p03 and p04 have no 6-month visit: they are not missing measurements.
    assert result["cohort_patients"] == 5
    assert result["eligible_patients"] == 3
    assert result["patients_without_visit"] == 2
    assert result["visits_in_scope"] == 3
    assert result["patients_with_measurement"] == 3
    assert result["missing_measurements"] == 0
    assert result["mean"] == pytest.approx(7.7 / 3)


def test_summarize_counts_missing_measurement_at_existing_visit(db: Path) -> None:
    with open_database(db) as connection:
        result = summarize_measure(connection, Filters(), "fvc_percent_predicted", "6_month")

    assert result["unit"] == "%"
    assert result["visits_in_scope"] == 3
    assert result["patients_with_measurement"] == 2
    assert result["missing_measurements"] == 1  # the explicit null at v02
    assert result["mean"] == pytest.approx(86.5)  # (85 + 88) / 2
    assert result["median"] == pytest.approx(86.5)
    assert result["minimum"] == pytest.approx(85)
    assert result["maximum"] == pytest.approx(88)


def test_summarize_uses_normalized_units(db: Path) -> None:
    with open_database(db) as connection:
        fvc = summarize_measure(connection, Filters(), "fvc", "baseline")
        dlco = summarize_measure(connection, Filters(), "dlco_percent_predicted", "baseline")

    # v04 arrived as 3100 ml and must be stored and aggregated as 3.1 L.
    assert fvc["maximum"] == pytest.approx(3.1)
    assert fvc["unit"] == "L"
    assert dlco["unit"] == "%"
    assert dlco["visits_in_scope"] == 5
    assert dlco["patients_with_measurement"] == 4
    assert dlco["missing_measurements"] == 1  # v09 has no DLCO row
    # Baseline visits are v01, v04, v06, v08 and v09; v09 has no DLCO row.
    assert dlco["mean"] == pytest.approx((55 + 76 + 48 + 40) / 4)


def test_summarize_with_filters(db: Path) -> None:
    with open_database(db) as connection:
        by_disease = summarize_measure(connection, Filters(disease_group="IPF"), "fvc", "baseline")
        by_site = summarize_measure(connection, Filters(site_id="s01"), "fvc", "baseline")
        site_6m = summarize_measure(connection, Filters(site_id="s01"), "fvc", "6_month")

    assert by_disease["cohort_patients"] == 3
    assert by_disease["mean"] == pytest.approx(2.8)  # (2.5 + 3.1 + 2.8) / 3
    assert by_site["cohort_patients"] == 2
    assert by_site["mean"] == pytest.approx(2.8)  # (2.5 + 3.1) / 2
    assert site_6m["cohort_patients"] == 2
    assert site_6m["mean"] == pytest.approx(2.55)  # (2.4 + 2.7) / 2


def test_empty_cohort_returns_nulls_not_nan(db: Path) -> None:
    with open_database(db) as connection:
        empty = summarize_measure(
            connection, Filters(disease_group="HP", site_id="s01"), "fvc", "baseline"
        )
        no_visits = summarize_measure(connection, Filters(disease_group="HP"), "fvc", "12_month")

    assert empty["cohort_patients"] == 0
    assert empty["eligible_patients"] == 0
    assert empty["visits_in_scope"] == 0
    assert empty["missing_measurements"] == 0
    for key in ("mean", "median", "minimum", "maximum"):
        assert empty[key] is None
        assert not isinstance(empty[key], float) or math.isfinite(empty[key])

    assert no_visits["cohort_patients"] == 1
    assert no_visits["eligible_patients"] == 0
    assert no_visits["patients_without_visit"] == 1
    assert no_visits["missing_measurements"] == 0
    assert no_visits["mean"] is None


def test_followup_completeness_denominators(db: Path) -> None:
    with open_database(db) as connection:
        overall = followup_completeness(connection, Filters())
        hp = followup_completeness(connection, Filters(disease_group="HP"))
        site = followup_completeness(connection, Filters(site_id="s01"))
        empty = followup_completeness(connection, Filters(disease_group="HP", site_id="s01"))

    assert overall["eligible_baseline_patients"] == 5
    intervals = {item["visit_type"]: item for item in overall["intervals"]}
    assert intervals["6_month"]["observed_patients"] == 3
    assert intervals["6_month"]["missing_patients"] == 2
    assert intervals["6_month"]["completeness_percent"] == pytest.approx(60.0)
    assert intervals["12_month"]["observed_patients"] == 2
    assert intervals["12_month"]["missing_patients"] == 3
    assert intervals["12_month"]["completeness_percent"] == pytest.approx(40.0)

    hp_intervals = {item["visit_type"]: item for item in hp["intervals"]}
    assert hp["eligible_baseline_patients"] == 1
    assert hp_intervals["6_month"]["completeness_percent"] == pytest.approx(0.0)
    assert hp_intervals["6_month"]["missing_patients"] == 1

    site_intervals = {item["visit_type"]: item for item in site["intervals"]}
    assert site["eligible_baseline_patients"] == 2
    assert site_intervals["6_month"]["completeness_percent"] == pytest.approx(100.0)
    assert site_intervals["12_month"]["completeness_percent"] == pytest.approx(50.0)

    assert empty["eligible_baseline_patients"] == 0
    for item in empty["intervals"]:
        assert item["observed_patients"] == 0
        assert item["missing_patients"] == 0
        assert item["completeness_percent"] is None


def test_data_quality_summary_matches_fixture(db: Path) -> None:
    with open_database(db) as connection:
        result = data_quality_summary(connection)

    assert result["patients"] == 5
    assert result["sites"] == 2
    assert result["visits"] == 10
    assert result["observations"] == 26
    assert result["expected_observations"] == 30
    assert result["missing_observations_at_existing_visits"] == 4
    assert result["stored_observations_by_measure"] == {
        "fvc": 10,
        "fvc_percent_predicted": 8,
        "dlco_percent_predicted": 8,
    }

    by_type = {item["visit_type"]: item for item in result["by_visit_type"]}
    assert by_type["baseline"] == {
        "visit_type": "baseline",
        "visits": 5,
        "patients_with_visit": 5,
        "patients_without_visit": 0,
        "expected_observations": 15,
        "stored_observations": 14,
        "missing_observations": 1,
    }
    assert by_type["6_month"]["visits"] == 3
    assert by_type["6_month"]["patients_without_visit"] == 2
    assert by_type["6_month"]["expected_observations"] == 9
    assert by_type["6_month"]["stored_observations"] == 7
    assert by_type["6_month"]["missing_observations"] == 2
    assert by_type["12_month"]["visits"] == 2
    assert by_type["12_month"]["patients_without_visit"] == 3
    assert by_type["12_month"]["expected_observations"] == 6
    assert by_type["12_month"]["stored_observations"] == 5
    assert by_type["12_month"]["missing_observations"] == 1

    # The DB cannot separate explicit nulls from absent records.
    assert result["explicit_null_split_available"] is False
    assert result["notes"]


@pytest.mark.parametrize(
    "filters",
    [
        {"disease_group": "COPD"},
        {"disease_group": "ipf"},
        {"sex": "other"},
        {"age_min": 10},
        {"age_max": 111},
        {"age_min": 70, "age_max": 60},
        {"site_id": "s99"},
        {"site_id": "s01' OR '1'='1"},
        {"disease_group": "IPF'; DROP TABLE patients;--"},
    ],
)
def test_invalid_filters_are_rejected(db: Path, filters: dict[str, object]) -> None:
    with open_database(db) as connection:
        with pytest.raises(InvalidArgument):
            count_cohort(connection, Filters(**filters))


@pytest.mark.parametrize(
    "measure,visit_type",
    [
        ("fev1", "baseline"),
        ("fvc", "3_month"),
        ("fvc; DROP TABLE observations", "baseline"),
        ("fvc", "baseline'; DROP TABLE visits;--"),
    ],
)
def test_invalid_measure_or_visit_type_is_rejected(db: Path, measure: str, visit_type: str) -> None:
    with open_database(db) as connection:
        with pytest.raises(InvalidArgument):
            summarize_measure(connection, Filters(), measure, visit_type)


def test_injection_attempts_leave_the_database_intact(db: Path) -> None:
    with open_database(db) as connection:
        with pytest.raises(InvalidArgument):
            count_cohort(connection, Filters(disease_group="IPF'; DROP TABLE patients;--"))
        assert count_cohort(connection, Filters())["patient_count"] == 5


def test_open_database_is_read_only(db: Path) -> None:
    with open_database(db) as connection:
        for statement in (
            "DELETE FROM observations",
            "UPDATE patients SET age_at_baseline = 1",
            "INSERT INTO sites VALUES ('s99', 'X', 'NL')",
        ):
            with pytest.raises(sqlite3.OperationalError):
                connection.execute(statement)


def test_open_database_rejects_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(sqlite3.Error):
        with open_database(tmp_path / "absent.sqlite3"):
            pass


def test_results_contain_no_identifiers(db: Path) -> None:
    with open_database(db) as connection:
        payloads = [
            count_cohort(connection, Filters()),
            summarize_measure(connection, Filters(), "fvc", "baseline"),
            followup_completeness(connection, Filters()),
            data_quality_summary(connection),
        ]
    serialized = json.dumps(payloads)
    for identifier in ("p01", "p02", "p03", "p04", "p05", "v01", "v10", "o01", "o27"):
        assert identifier not in serialized
