"""ETL tests against small hand-written fixtures."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from clinical_data_mcp.etl import BuildError, build, format_summary, load_report, write_report
from clinical_data_mcp.schema import connect_readonly
from clinical_data_mcp.synthetic import DEFAULT_SEED, generate

CLEAN = Path(__file__).parent / "fixtures" / "clean"
MALFORMED = Path(__file__).parent / "fixtures" / "malformed"


def _rows(db: Path, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(db)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute(sql, params).fetchall()


def _strict_connection(db: Path) -> sqlite3.Connection:
    """A writer connection with foreign keys enabled (SQLite defaults them off)."""
    connection = sqlite3.connect(db)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _dump(db: Path) -> dict[str, list[tuple[object, ...]]]:
    tables = ("sites", "patients", "visits", "observations")
    contents: dict[str, list[tuple[object, ...]]] = {}
    with closing(sqlite3.connect(db)) as connection:
        for table in tables:
            contents[table] = connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
    return contents


def test_clean_fixture_loads_with_expected_counts(tmp_path: Path) -> None:
    db = tmp_path / "clean.sqlite3"
    report = build(CLEAN, db)

    assert report["tables"] == {"sites": 2, "patients": 4, "visits": 6, "observations": 18}
    assert report["rejected_records"] == 0
    assert report["missing_observations"] == 1
    assert report["expected_observations"] == 18
    assert report["stored_observations"] == 18
    assert report["absent_observations"] == 0
    assert report["unit_conversions"] == {"fvc_ml_to_l": 2}
    assert report["visits_by_type"] == {"12_month": 1, "6_month": 1, "baseline": 4}
    assert report["patients_by_disease_group"] == {"HP": 1, "IPF": 2, "SSc-ILD": 1}
    assert [row["patient_id"] for row in _rows(db, "SELECT patient_id FROM patients")] == [
        "p01",
        "p02",
        "p03",
        "p04",
    ]


def test_schema_constraints_and_foreign_keys_hold(tmp_path: Path) -> None:
    db = tmp_path / "clean.sqlite3"
    build(CLEAN, db)

    with pytest.raises(sqlite3.IntegrityError):
        with closing(_strict_connection(db)) as connection:
            connection.execute("INSERT INTO patients VALUES ('pX', 'nope', 40, 'female', 'IPF')")
    with pytest.raises(sqlite3.IntegrityError):
        with closing(_strict_connection(db)) as connection:
            connection.execute("INSERT INTO visits VALUES ('vX', 'pX', 'baseline', '2020-01-01')")
    with pytest.raises(sqlite3.IntegrityError):
        with closing(_strict_connection(db)) as connection:
            connection.execute("INSERT INTO observations VALUES ('oX', 'vX', 'fvc', 2.0, 'L')")
    with pytest.raises(sqlite3.IntegrityError):
        with closing(_strict_connection(db)) as connection:
            connection.execute("INSERT INTO observations VALUES ('oY', 'v01', 'fvc', 1.0, 'ml')")
    with pytest.raises(sqlite3.IntegrityError):
        with closing(_strict_connection(db)) as connection:
            connection.execute("INSERT INTO visits VALUES ('vY', 'p01', 'baseline', '2020-01-02')")

    with closing(_strict_connection(db)) as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_readonly_connection_rejects_writes(tmp_path: Path) -> None:
    db = tmp_path / "clean.sqlite3"
    build(CLEAN, db)

    connection = connect_readonly(db)
    try:
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("DELETE FROM patients")
        assert connection.execute("SELECT count(*) FROM patients").fetchone()[0] == 4
    finally:
        connection.close()


def test_unit_normalisation_fvc_ml_to_litres(tmp_path: Path) -> None:
    db = tmp_path / "clean.sqlite3"
    build(CLEAN, db)

    values = {
        row["visit_id"]: row["value"]
        for row in _rows(db, "SELECT visit_id, value FROM observations WHERE measure = 'fvc'")
    }
    assert values["v02"] == pytest.approx(2.4)
    assert values["v04"] == pytest.approx(2.1)
    assert values["v01"] == pytest.approx(2.5)
    assert all(
        row["unit"] == "L"
        for row in _rows(db, "SELECT unit FROM observations WHERE measure = 'fvc'")
    )


def test_missing_observation_is_skipped_not_rejected(tmp_path: Path) -> None:
    db = tmp_path / "clean.sqlite3"
    report = build(CLEAN, db)

    assert report["missing_observations"] == 1
    assert report["sources"]["observations.jsonl"]["rejected"] == 0
    # A null does not occupy the (visit, measure) slot, so a later real value is still stored.
    assert [
        tuple(row)
        for row in _rows(
            db,
            "SELECT observation_id, value FROM observations WHERE visit_id = 'v02'"
            " AND measure = 'fvc_percent_predicted'",
        )
    ] == [("o19", 68.0)]


def test_malformed_records_are_rejected_and_reported(tmp_path: Path) -> None:
    db = tmp_path / "malformed.sqlite3"
    report = build(MALFORMED, db)

    assert report["rejected_records"] == 23
    assert report["sources"]["sites.csv"]["rejected"] == 1
    assert report["sources"]["patients.csv"]["rejected"] == 6
    assert report["sources"]["visits.jsonl"]["rejected"] == 6
    assert report["sources"]["observations.jsonl"]["rejected"] == 10

    by_reason = {item["reason"] for item in report["rejections"]}
    assert {
        "invalid_country",
        "unknown_site",
        "duplicate",
        "invalid_age_at_baseline",
        "invalid_sex",
        "invalid_disease_group",
        "invalid_patient_id",
        "unknown_patient",
        "invalid_visit_type",
        "duplicate_patient_visit_type",
        "invalid_visit_date",
        "invalid_json",
        "unknown_visit",
        "duplicate_visit_measure",
        "invalid_measure",
        "invalid_value",
        "invalid_unit",
        "value_out_of_range",
    } <= by_reason

    assert report["tables"]["patients"] == 4
    assert report["tables"]["sites"] == 2
    assert report["tables"]["observations"] == 18
    # Duplicates never overwrite the first record.
    assert _rows(db, "SELECT age_at_baseline FROM patients WHERE patient_id='p01'")[0][0] == 60
    assert _rows(db, "SELECT value FROM observations WHERE observation_id='o01'")[0][0] == 2.5


def test_duplicates_count_as_rejections_and_first_record_wins(tmp_path: Path) -> None:
    report = build(MALFORMED, tmp_path / "malformed.sqlite3")

    assert report["sources"]["patients.csv"]["duplicates"] == 1
    assert report["sources"]["visits.jsonl"]["duplicates"] == 2
    assert report["sources"]["observations.jsonl"]["duplicates"] == 4
    assert report["sources"]["patients.csv"]["records"] == 10
    assert report["sources"]["patients.csv"]["accepted"] == 4
    assert report["sources"]["patients.csv"]["rejected"] == 6


def test_repeated_id_is_duplicate_even_when_first_copy_was_null_or_invalid(tmp_path: Path) -> None:
    db = tmp_path / "malformed.sqlite3"
    report = build(MALFORMED, db)

    reasons = {
        (item["record"], item["reason"])
        for item in report["rejections"]
        if item["source"] == "observations.jsonl"
    }
    # o05 (null) and o22 (invalid measure) reappear verbatim; both count as duplicates.
    assert ("o05", "duplicate") in reasons
    assert ("o22", "duplicate") in reasons
    assert ("o05", "invalid_value") not in reasons
    assert report["missing_observations"] == 1


def test_missing_source_file_is_fatal_and_leaves_no_database(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "sites.csv").write_text("site_id,site_name,country\ns01,A,NL\n", encoding="utf-8")
    db = tmp_path / "out.sqlite3"

    with pytest.raises(BuildError):
        build(source, db)
    assert not db.exists()
    assert not list(tmp_path.glob("*.tmp"))


def test_missing_column_is_fatal_and_preserves_existing_database(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "sites.csv").write_text("site_id,country\ns01,NL\n", encoding="utf-8")
    (source / "patients.csv").write_text("patient_id,site_id\n", encoding="utf-8")
    (source / "visits.jsonl").write_text("", encoding="utf-8")
    (source / "observations.jsonl").write_text("", encoding="utf-8")
    db = tmp_path / "out.sqlite3"
    db.write_bytes(b"previous-build")

    with pytest.raises(BuildError, match="site_name"):
        build(source, db)
    assert db.read_bytes() == b"previous-build"
    assert not list(tmp_path.glob("*.tmp"))


def test_repeated_builds_are_logically_equivalent(tmp_path: Path) -> None:
    first = tmp_path / "a.sqlite3"
    second = tmp_path / "b.sqlite3"
    build(MALFORMED, first)
    build(MALFORMED, second)

    assert _dump(first) == _dump(second)


def test_report_round_trips_through_file_and_summary(tmp_path: Path) -> None:
    db = tmp_path / "clean.sqlite3"
    report_path = tmp_path / "report.json"
    report = build(CLEAN, db, report_path)

    assert load_report(report_path) == report
    summary = format_summary(report)
    assert "sites=2 patients=4 visits=6 observations=18" in summary
    assert "Explicit null observations: 1" in summary
    assert "Absent observations at existing visits: 0" in summary
    assert "Not stored: 0 (1 explicit null, 0 absent)" in summary
    assert "FVC converted from ml to L: 2" in summary

    other = tmp_path / "explicit.json"
    write_report(other, report)
    assert json.loads(other.read_text(encoding="utf-8"))["tables"]["patients"] == 4


def test_known_aggregate_matches_fixture(tmp_path: Path) -> None:
    db = tmp_path / "clean.sqlite3"
    build(CLEAN, db)

    row = _rows(
        db,
        """
        SELECT p.disease_group,
               count(DISTINCT p.patient_id) AS patients,
               count(DISTINCT v.visit_id) AS visits,
               avg(o.value) AS mean_percent_predicted
        FROM patients p
        JOIN visits v ON v.patient_id = p.patient_id
        JOIN observations o ON o.visit_id = v.visit_id
        WHERE o.measure = 'fvc_percent_predicted'
        GROUP BY p.disease_group
        ORDER BY p.disease_group
        """,
    )
    assert [tuple(row) for row in row] == [
        ("HP", 1, 2, pytest.approx((55 + 58) / 2)),
        ("IPF", 2, 3, pytest.approx((70 + 82 + 68) / 3)),
        ("SSc-ILD", 1, 1, pytest.approx(65.0)),
    ]


def test_generation_is_deterministic(tmp_path: Path) -> None:
    first = tmp_path / "a"
    second = tmp_path / "b"
    counts_a = generate(first, seed=DEFAULT_SEED)
    counts_b = generate(second, seed=DEFAULT_SEED)

    assert counts_a == counts_b
    for name in ("sites.csv", "patients.csv", "visits.jsonl", "observations.jsonl"):
        assert (first / name).read_bytes() == (second / name).read_bytes()


def test_generated_dataset_has_documented_shape(tmp_path: Path) -> None:
    source = tmp_path / "source"
    generate(source, seed=DEFAULT_SEED)
    db = tmp_path / "clinical.sqlite3"
    report = build(source, db)

    assert report["tables"]["sites"] == 3
    assert report["tables"]["patients"] == 500
    assert report["patients_by_disease_group"] == {
        "HP": 88,
        "IPF": 220,
        "SSc-ILD": 180,
        "other ILD": 12,
    }
    assert report["rejected_records"] == 0
    assert report["expected_observations"] == 4050
    assert report["stored_observations"] == 3754
    assert report["missing_observations"] == 174
    assert report["absent_observations"] == 122
    assert (
        report["stored_observations"]
        + report["missing_observations"]
        + report["absent_observations"]
        == report["expected_observations"]
    )
    assert sum(report["visits_by_type"].values()) == report["tables"]["visits"]

    with closing(_strict_connection(db)) as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        sites_used = {row[0] for row in connection.execute("SELECT DISTINCT site_id FROM patients")}
    assert sites_used == {"s01", "s02", "s03"}


def test_generated_dataset_tolerates_different_seed(tmp_path: Path) -> None:
    source = tmp_path / "source"
    generate(source, seed=7)
    report = build(source, tmp_path / "clinical.sqlite3")

    assert report["tables"]["patients"] == 500
    assert report["rejected_records"] == 0
