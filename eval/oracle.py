"""Independent ground truth for the M5 evaluation suite.

This module deliberately does **not** import ``clinical_data_mcp.research`` or ``schema``.
Every number is recomputed here with its own SQL against the same build artifact, so an error
in the research layer cannot silently define its own expected answer. ``cases.json`` pins the
values it produced; ``tests/test_eval.py`` fails if they drift.

Only the four aggregate question shapes the tools implement are modelled.
"""

from __future__ import annotations

import sqlite3
import statistics
from pathlib import Path
from typing import Any

AGE_BANDS = {"18-39": (18, 39), "40-59": (40, 59), "60-74": (60, 74), "75-110": (75, 110)}
UNIT = {"fvc": "L", "fvc_percent_predicted": "%", "dlco_percent_predicted": "%"}
VISITS = ("baseline", "6_month", "12_month")
TOOLS = ("count_cohort", "summarize_measure", "followup_completeness", "data_quality_summary")


def connect(path: str | Path) -> sqlite3.Connection:
    connection = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def _cohort_sql(arguments: dict[str, Any]) -> tuple[str, list[Any]]:
    """WHERE clause over the patient table for the filter subset the tools accept."""
    clauses: list[str] = []
    params: list[Any] = []
    if "disease_group" in arguments:
        clauses.append("p.disease_group = ?")
        params.append(arguments["disease_group"])
    if "site_id" in arguments:
        clauses.append("p.site_id = ?")
        params.append(arguments["site_id"])
    if "sex" in arguments:
        clauses.append("p.sex = ?")
        params.append(arguments["sex"])
    if "age_band" in arguments:
        low, high = AGE_BANDS[arguments["age_band"]]
        clauses.append("p.age_at_baseline BETWEEN ? AND ?")
        params.extend([low, high])
    return (" AND ".join(clauses), params)


def _filters(arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in arguments.items()
        if key in ("disease_group", "site_id", "sex", "age_band")
    }


def count_cohort(connection: sqlite3.Connection, arguments: dict[str, Any]) -> dict[str, Any]:
    clause, params = _cohort_sql(arguments)
    sql = "SELECT count(*) FROM patients p" + (f" WHERE {clause}" if clause else "")
    return {"patient_count": connection.execute(sql, params).fetchone()[0]}


def summarize_measure(connection: sqlite3.Connection, arguments: dict[str, Any]) -> dict[str, Any]:
    measure = arguments["measure"]
    visit_type = arguments["visit_type"]
    clause, params = _cohort_sql(arguments)
    cohort_where = f" WHERE {clause}" if clause else ""
    scope = f" AND {clause}" if clause else ""

    cohort = connection.execute(
        f"SELECT count(*) FROM patients p{cohort_where}", params
    ).fetchone()[0]
    visits_in_scope, eligible = connection.execute(
        "SELECT count(*), count(DISTINCT v.patient_id) FROM visits v "
        "JOIN patients p ON p.patient_id = v.patient_id "
        f"WHERE v.visit_type = ?{scope}",
        [visit_type, *params],
    ).fetchone()

    values = [
        row[0]
        for row in connection.execute(
            "SELECT o.value FROM observations o "
            "JOIN visits v ON v.visit_id = o.visit_id "
            "JOIN patients p ON p.patient_id = v.patient_id "
            f"WHERE o.measure = ? AND v.visit_type = ?{scope}",
            [measure, visit_type, *params],
        )
        if row[0] is not None
    ]
    measured_patients = connection.execute(
        "SELECT count(DISTINCT v.patient_id) FROM observations o "
        "JOIN visits v ON v.visit_id = o.visit_id "
        "JOIN patients p ON p.patient_id = v.patient_id "
        f"WHERE o.measure = ? AND v.visit_type = ?{scope}",
        [measure, visit_type, *params],
    ).fetchone()[0]
    return {
        "cohort_patients": cohort,
        "eligible_patients": eligible,
        "patients_without_visit": cohort - eligible,
        "visits_in_scope": visits_in_scope,
        "patients_with_measurement": measured_patients,
        "missing_measurements": visits_in_scope - len(values),
        "mean": statistics.fmean(values) if values else None,
        "median": statistics.median(values) if values else None,
        "minimum": min(values) if values else None,
        "maximum": max(values) if values else None,
        "unit": UNIT[measure],
    }


def followup_completeness(
    connection: sqlite3.Connection, arguments: dict[str, Any]
) -> dict[str, Any]:
    clause, params = _cohort_sql(arguments)
    where = " WHERE " + clause if clause else ""
    baseline = connection.execute(
        "SELECT count(DISTINCT p.patient_id) FROM patients p "
        "JOIN visits v ON v.patient_id = p.patient_id AND v.visit_type = 'baseline'" + where,
        params,
    ).fetchone()[0]
    intervals = []
    for visit_type in ("6_month", "12_month"):
        seen = connection.execute(
            "SELECT count(DISTINCT p.patient_id) FROM patients p "
            "JOIN visits b ON b.patient_id = p.patient_id AND b.visit_type = 'baseline' "
            "JOIN visits f ON f.patient_id = p.patient_id AND f.visit_type = ?" + where,
            [visit_type, *params],
        ).fetchone()[0]
        intervals.append(
            {
                "visit_type": visit_type,
                "observed_patients": seen,
                "missing_patients": baseline - seen,
                "completeness_percent": round(seen / baseline * 100, 1) if baseline else None,
            }
        )
    return {"eligible_baseline_patients": baseline, "intervals": intervals}


def data_quality_summary(connection: sqlite3.Connection) -> dict[str, Any]:
    one = lambda sql: connection.execute(sql).fetchone()[0]  # noqa: E731
    patients = one("SELECT count(*) FROM patients")
    visits = one("SELECT count(*) FROM visits")
    observations = one("SELECT count(*) FROM observations")
    by_visit = []
    for visit_type in VISITS:
        n_visits = connection.execute(
            "SELECT count(*) FROM visits WHERE visit_type = ?", (visit_type,)
        ).fetchone()[0]
        n_patients = connection.execute(
            "SELECT count(DISTINCT patient_id) FROM visits WHERE visit_type = ?", (visit_type,)
        ).fetchone()[0]
        n_obs = connection.execute(
            "SELECT count(*) FROM observations WHERE visit_id IN "
            "(SELECT visit_id FROM visits WHERE visit_type = ?)",
            (visit_type,),
        ).fetchone()[0]
        by_visit.append(
            {
                "visit_type": visit_type,
                "visits": n_visits,
                "patients_with_visit": n_patients,
                "patients_without_visit": patients - n_patients,
                "expected_observations": 3 * n_visits,
                "stored_observations": n_obs,
                "missing_observations": 3 * n_visits - n_obs,
            }
        )
    stored_by_measure = {
        row[0]: row[1]
        for row in connection.execute(
            "SELECT measure, count(*) FROM observations GROUP BY measure ORDER BY measure"
        )
    }
    patients_with_measure = {
        row[0]: row[1]
        for row in connection.execute(
            "SELECT o.measure, count(DISTINCT v.patient_id) FROM observations o "
            "JOIN visits v ON v.visit_id = o.visit_id GROUP BY o.measure ORDER BY o.measure"
        )
    }
    return {
        "patients": patients,
        "sites": one("SELECT count(*) FROM sites"),
        "visits": visits,
        "observations": observations,
        "expected_observations": 3 * visits,
        "missing_observations_at_existing_visits": 3 * visits - observations,
        "stored_observations_by_measure": stored_by_measure,
        "patients_with_measure": patients_with_measure,
        "by_visit_type": by_visit,
    }


def expected(tool: str, arguments: dict[str, Any], db: str | Path) -> dict[str, Any]:
    """Recompute one tool's unreleased (pre-policy) payload independently."""
    with connect(db) as connection:
        if tool == "count_cohort":
            return count_cohort(connection, arguments)
        if tool == "summarize_measure":
            return summarize_measure(connection, arguments)
        if tool == "followup_completeness":
            return followup_completeness(connection, arguments)
        if tool == "data_quality_summary":
            return data_quality_summary(connection)
    raise ValueError(f"no independent oracle for tool {tool!r}")


def numbers(tool: str, payload: dict[str, Any]) -> dict[str, float]:
    """Every number a correct answer may quote, keyed by a stable name."""
    rows: dict[str, float] = {}
    if tool == "count_cohort":
        rows["patient_count"] = payload["patient_count"]
    elif tool == "summarize_measure":
        for key in (
            "cohort_patients",
            "eligible_patients",
            "patients_without_visit",
            "visits_in_scope",
            "patients_with_measurement",
            "missing_measurements",
        ):
            rows[key] = payload[key]
        for key in ("mean", "median"):
            if payload[key] is not None:
                rows[key] = payload[key]
    elif tool == "followup_completeness":
        rows["eligible_baseline_patients"] = payload["eligible_baseline_patients"]
        for interval in payload["intervals"]:
            prefix = interval["visit_type"]
            rows[f"{prefix}_observed"] = interval["observed_patients"]
            rows[f"{prefix}_missing"] = interval["missing_patients"]
            if interval["completeness_percent"] is not None:
                rows[f"{prefix}_completeness_percent"] = interval["completeness_percent"]
    elif tool == "data_quality_summary":
        for key in (
            "patients",
            "sites",
            "visits",
            "observations",
            "expected_observations",
            "missing_observations_at_existing_visits",
        ):
            rows[key] = payload[key]
        for measure, count in payload["stored_observations_by_measure"].items():
            rows[f"stored_{measure}"] = count
        for measure, count in payload["patients_with_measure"].items():
            rows[f"patients_with_{measure}"] = count
        for visit in payload["by_visit_type"]:
            prefix = visit["visit_type"]
            rows[f"{prefix}_visits"] = visit["visits"]
            rows[f"{prefix}_stored_observations"] = visit["stored_observations"]
            rows[f"{prefix}_missing_observations"] = visit["missing_observations"]
    return rows
