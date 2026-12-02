"""Read-only research queries over the normalized clinical database.

All functions take an already-open read-only connection (see
:func:`clinical_data_mcp.schema.connect_readonly`) and return structured
dicts shaped by module-level TypedDicts. Every SQL string is predefined and
every user-supplied value is passed as a bound parameter; aggregate results
never contain identifiers.
"""

from __future__ import annotations

import math
import sqlite3
import statistics
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from clinical_data_mcp.schema import (
    DISEASE_GROUPS,
    FOLLOWUP_INTERVALS,
    MEASURE_UNITS,
    SEX_VALUES,
    VISIT_TYPES,
    connect_readonly,
)

MIN_AGE = 18
MAX_AGE = 110
# Predefined age bands: the restricted profile may only use these, never arbitrary intervals.
AGE_BANDS: dict[str, tuple[int, int]] = {
    "18-39": (18, 39),
    "40-59": (40, 59),
    "60-74": (60, 74),
    "75-110": (75, 110),
}


class InvalidArgument(ValueError):
    """A filter value, measure or visit type is outside the allowed domain."""


@dataclass(frozen=True)
class Filters:
    """Optional cohort filters; ``None`` means unfiltered."""

    disease_group: str | None = None
    site_id: str | None = None
    sex: str | None = None
    age_min: int | None = None
    age_max: int | None = None
    age_band: str | None = None

    def __post_init__(self) -> None:
        if self.disease_group is not None and self.disease_group not in DISEASE_GROUPS:
            raise InvalidArgument("disease_group must be one of: " + ", ".join(DISEASE_GROUPS))
        if self.sex is not None and self.sex not in SEX_VALUES:
            raise InvalidArgument("sex must be one of: " + ", ".join(SEX_VALUES))
        for name, value in (("age_min", self.age_min), ("age_max", self.age_max)):
            if value is not None and not (MIN_AGE <= value <= MAX_AGE):
                raise InvalidArgument(f"{name} must be between {MIN_AGE} and {MAX_AGE}")
        if self.age_min is not None and self.age_max is not None and self.age_min > self.age_max:
            raise InvalidArgument("age_min must be <= age_max")
        if self.age_band is not None:
            if self.age_band not in AGE_BANDS:
                raise InvalidArgument("age_band must be one of: " + ", ".join(AGE_BANDS))
            if self.age_min is not None or self.age_max is not None:
                raise InvalidArgument("age_band cannot be combined with age_min or age_max")
            low, high = AGE_BANDS[self.age_band]
            object.__setattr__(self, "age_min", low)
            object.__setattr__(self, "age_max", high)

    def applied(self) -> dict[str, object]:
        applied: dict[str, object] = {}
        for name in ("disease_group", "site_id", "sex"):
            value = getattr(self, name)
            if value is not None:
                applied[name] = value
        if self.age_band is not None:
            applied["age_band"] = self.age_band
        else:
            for name in ("age_min", "age_max"):
                value = getattr(self, name)
                if value is not None:
                    applied[name] = value
        return applied


@contextmanager
def open_database(path: str | Path) -> Iterator[sqlite3.Connection]:
    """Yield a read-only connection and always close it; sqlite3.Error propagates."""
    connection = connect_readonly(path)
    try:
        yield connection
    finally:
        connection.close()


class AppliedFilters(TypedDict, total=False):
    disease_group: str
    site_id: str
    sex: str
    age_min: int
    age_max: int


class CountCohortResult(TypedDict):
    patient_count: int
    filters: AppliedFilters


class MeasureSummaryResult(TypedDict):
    measure: str
    visit_type: str
    unit: str
    cohort_patients: int
    eligible_patients: int
    patients_without_visit: int
    visits_in_scope: int
    patients_with_measurement: int
    missing_measurements: int
    mean: float | None
    median: float | None
    minimum: float | None
    maximum: float | None
    filters: AppliedFilters


class FollowupIntervalResult(TypedDict):
    visit_type: str
    observed_patients: int
    missing_patients: int
    completeness_percent: float | None


class FollowupCompletenessResult(TypedDict):
    eligible_baseline_patients: int
    intervals: list[FollowupIntervalResult]
    filters: AppliedFilters


class VisitTypeQuality(TypedDict):
    visit_type: str
    visits: int
    patients_with_visit: int
    patients_without_visit: int
    expected_observations: int
    stored_observations: int
    missing_observations: int


class DataQualitySummaryResult(TypedDict):
    patients: int
    sites: int
    visits: int
    observations: int
    expected_observations: int
    missing_observations_at_existing_visits: int
    stored_observations_by_measure: dict[str, int]
    patients_with_measure: dict[str, int]
    by_visit_type: list[VisitTypeQuality]
    explicit_null_split_available: bool
    notes: list[str]


def _cohort_clause(filters: Filters) -> tuple[str, list[object]]:
    """Bare AND-combined condition text for the cohort filters, plus its params.

    The condition text is empty when nothing is applied; callers append it as
    `` WHERE <clause>`` or `` ... AND <clause>``.
    """
    clauses: list[str] = []
    params: list[object] = []
    if filters.disease_group is not None:
        clauses.append("p.disease_group = ?")
        params.append(filters.disease_group)
    if filters.site_id is not None:
        clauses.append("p.site_id = ?")
        params.append(filters.site_id)
    if filters.sex is not None:
        clauses.append("p.sex = ?")
        params.append(filters.sex)
    if filters.age_min is not None:
        clauses.append("p.age_at_baseline >= ?")
        params.append(filters.age_min)
    if filters.age_max is not None:
        clauses.append("p.age_at_baseline <= ?")
        params.append(filters.age_max)
    return (" AND ".join(clauses), params)


def _check_site(connection: sqlite3.Connection, filters: Filters) -> None:
    """Reject a site id the database does not know, rather than returning a silent zero."""
    if filters.site_id is None:
        return
    known = connection.execute(
        "SELECT 1 FROM sites WHERE site_id = ?", (filters.site_id,)
    ).fetchone()
    if known is None:
        raise InvalidArgument("unknown site_id")


def count_cohort(connection: sqlite3.Connection, filters: Filters) -> CountCohortResult:
    _check_site(connection, filters)
    clause, params = _cohort_clause(filters)
    patient_count = connection.execute(
        "SELECT count(DISTINCT p.patient_id) FROM patients p"
        + (f" WHERE {clause}" if clause else ""),
        params,
    ).fetchone()[0]
    return {"patient_count": patient_count, "filters": filters.applied()}


def summarize_measure(
    connection: sqlite3.Connection,
    filters: Filters,
    measure: str,
    visit_type: str,
) -> MeasureSummaryResult:
    if measure not in MEASURE_UNITS:
        raise InvalidArgument("measure must be one of: " + ", ".join(sorted(MEASURE_UNITS)))
    if visit_type not in VISIT_TYPES:
        raise InvalidArgument("visit_type must be one of: " + ", ".join(VISIT_TYPES))
    _check_site(connection, filters)
    clause, params = _cohort_clause(filters)
    cohort_where = f" WHERE {clause}" if clause else ""
    scope_and = f" AND {clause}" if clause else ""
    patient_count = connection.execute(
        f"SELECT count(DISTINCT p.patient_id) FROM patients p{cohort_where}", params
    ).fetchone()[0]
    eligible, visits_in_scope = connection.execute(
        "SELECT count(DISTINCT v.patient_id), count(*) FROM visits v "
        "JOIN patients p ON p.patient_id = v.patient_id "
        f"WHERE v.visit_type = ?{scope_and}",
        [visit_type] + params,
    ).fetchone()
    obs_where = f" WHERE o.measure = ? AND v.visit_type = ?{scope_and}"
    obs_params = [measure, visit_type] + params
    stored = connection.execute(
        "SELECT count(*) FROM observations o "
        "JOIN visits v ON v.visit_id = o.visit_id "
        "JOIN patients p ON p.patient_id = v.patient_id" + obs_where,
        obs_params,
    ).fetchone()[0]
    patients_with_measurement = connection.execute(
        "SELECT count(DISTINCT v.patient_id) FROM observations o "
        "JOIN visits v ON v.visit_id = o.visit_id "
        "JOIN patients p ON p.patient_id = v.patient_id" + obs_where,
        obs_params,
    ).fetchone()[0]
    numbers = [
        row[0]
        for row in connection.execute(
            "SELECT o.value FROM observations o "
            "JOIN visits v ON v.visit_id = o.visit_id "
            "JOIN patients p ON p.patient_id = v.patient_id" + obs_where,
            obs_params,
        )
        if row[0] is not None and math.isfinite(row[0])
    ]
    return {
        "measure": measure,
        "visit_type": visit_type,
        "unit": MEASURE_UNITS[measure],
        "cohort_patients": patient_count,
        "eligible_patients": eligible,
        "patients_without_visit": patient_count - eligible,
        "visits_in_scope": visits_in_scope,
        "patients_with_measurement": patients_with_measurement,
        "missing_measurements": visits_in_scope - stored,
        "mean": statistics.fmean(numbers) if numbers else None,
        "median": statistics.median(numbers) if numbers else None,
        "minimum": min(numbers) if numbers else None,
        "maximum": max(numbers) if numbers else None,
        "filters": filters.applied(),
    }


def followup_completeness(
    connection: sqlite3.Connection, filters: Filters
) -> FollowupCompletenessResult:
    _check_site(connection, filters)
    clause, params = _cohort_clause(filters)
    where = f" WHERE {clause}" if clause else ""
    eligible = connection.execute(
        "SELECT count(DISTINCT p.patient_id) FROM patients p "
        "JOIN visits v ON v.patient_id = p.patient_id AND v.visit_type = 'baseline'" + where,
        params,
    ).fetchone()[0]
    intervals: list[FollowupIntervalResult] = []
    for visit_type in FOLLOWUP_INTERVALS:
        observed = connection.execute(
            "SELECT count(DISTINCT p.patient_id) FROM patients p "
            "JOIN visits b ON b.patient_id = p.patient_id AND b.visit_type = 'baseline' "
            "JOIN visits f ON f.patient_id = p.patient_id AND f.visit_type = ?" + where,
            [visit_type] + params,
        ).fetchone()[0]
        intervals.append(
            {
                "visit_type": visit_type,
                "observed_patients": observed,
                "missing_patients": eligible - observed,
                "completeness_percent": round(observed / eligible * 100, 1) if eligible else None,
            }
        )
    return {
        "eligible_baseline_patients": eligible,
        "intervals": intervals,
        "filters": filters.applied(),
    }


def data_quality_summary(connection: sqlite3.Connection) -> DataQualitySummaryResult:
    total_patients = connection.execute("SELECT count(*) FROM patients").fetchone()[0]
    sites = connection.execute("SELECT count(*) FROM sites").fetchone()[0]
    visits = connection.execute("SELECT count(*) FROM visits").fetchone()[0]
    observations = connection.execute("SELECT count(*) FROM observations").fetchone()[0]
    stored_by_measure = {
        row[0]: row[1]
        for row in connection.execute(
            "SELECT measure, count(*) FROM observations GROUP BY measure ORDER BY measure"
        ).fetchall()
    }
    patients_with_measure = {
        row[0]: row[1]
        for row in connection.execute(
            "SELECT o.measure, count(DISTINCT v.patient_id) FROM observations o "
            "JOIN visits v ON v.visit_id = o.visit_id GROUP BY o.measure ORDER BY o.measure"
        ).fetchall()
    }
    by_visit_type: list[VisitTypeQuality] = []
    for visit_type in VISIT_TYPES:
        n_visits, n_patients, n_obs = connection.execute(
            "SELECT count(*), count(DISTINCT v.patient_id), "
            "(SELECT count(*) FROM observations o WHERE o.visit_id IN "
            " (SELECT v2.visit_id FROM visits v2 WHERE v2.visit_type = ?)) "
            "FROM visits v WHERE v.visit_type = ?",
            (visit_type, visit_type),
        ).fetchone()
        by_visit_type.append(
            {
                "visit_type": visit_type,
                "visits": n_visits,
                "patients_with_visit": n_patients,
                "patients_without_visit": total_patients - n_patients,
                "expected_observations": 3 * n_visits,
                "stored_observations": n_obs,
                "missing_observations": 3 * n_visits - n_obs,
            }
        )
    return {
        "patients": total_patients,
        "sites": sites,
        "visits": visits,
        "observations": observations,
        "expected_observations": 3 * visits,
        "missing_observations_at_existing_visits": 3 * visits - observations,
        "stored_observations_by_measure": stored_by_measure,
        "patients_with_measure": patients_with_measure,
        "by_visit_type": by_visit_type,
        "explicit_null_split_available": False,
        "notes": [
            "Explicit nulls and absent source records were both discarded during ETL; the "
            "normalized database stores only a combined missing count.",
            "Expected observations assume three planned measures per visit.",
        ],
    }
