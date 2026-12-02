"""Deterministic ETL from synthetic source files into SQLite.

This module is the only database writer. Runtime code must open the result through
:func:`clinical_data_mcp.schema.connect_readonly`.

Policies
--------
- **Rejections are recorded, never dropped.** Every malformed record lands in the data-quality
  report with a reason code; the build still succeeds and loads the valid remainder.
- **Duplicates: first occurrence wins.** Source order is fixed by the input files, so the
  surviving record is deterministic. A repeated id is a duplicate even when the first copy was
  a null or an invalid record; a second record for the same ``(visit_id, measure)`` is one too.
  Duplicates are counted as duplicates *and* as rejections, so records = accepted + rejected.
- **Missing is not invalid.** An observation with an explicit ``null`` value is counted as a
  missing observation and not inserted; it does not occupy the ``(visit_id, measure)`` slot, so
  a later record with a real value for the same measurement is still accepted.
- **Fatal failures leave nothing behind.** Missing source file, missing CSV column or an
  escaping SQLite error aborts the build; the database is assembled in a temporary file and
  moved into place only after a clean commit.
"""

from __future__ import annotations

import csv
import json
import os
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from clinical_data_mcp.schema import SCHEMA_SQL

REQUIRED_COLUMNS = {
    "sites.csv": ("site_id", "site_name", "country"),
    "patients.csv": ("patient_id", "site_id", "age_at_baseline", "sex", "disease_group"),
}

SOURCE_FILES = ("sites.csv", "patients.csv", "visits.jsonl", "observations.jsonl")

_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_DISEASE_LABELS = {
    "ipf": "IPF",
    "ssc-ild": "SSc-ILD",
    "hp": "HP",
    "other": "other ILD",
    "otherild": "other ILD",
}
_SEX_LABELS = {"f": "female", "female": "female", "m": "male", "male": "male"}
_VISIT_TYPES = {
    "baseline": "baseline",
    "6month": "6_month",
    "6months": "6_month",
    "12month": "12_month",
    "12months": "12_month",
}
_LITRES = {"l", "liter", "liters", "litre", "litres"}
_MILLILITRES = {"ml", "milliliter", "milliliters", "millilitre", "millilitres"}
_PERCENT = {"%", "percent", "pct"}
FVC_RANGE = (0.3, 10.0)
PERCENT_RANGE = (0.0, 200.0)
MAX_REPORTED_REJECTIONS = 500


class BuildError(RuntimeError):
    """Fatal source problem: the build stops and no database is produced."""


@dataclass
class SourceStats:
    records: int = 0
    accepted: int = 0
    rejected: int = 0
    duplicates: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "records": self.records,
            "accepted": self.accepted,
            "rejected": self.rejected,
            "duplicates": self.duplicates,
        }


@dataclass
class _Collector:
    stats: dict[str, SourceStats] = field(
        default_factory=lambda: {name: SourceStats() for name in SOURCE_FILES}
    )
    rejections: list[dict[str, object]] = field(default_factory=list)
    rejection_count: int = 0

    def reject(self, source: str, record_id: object, reason: str) -> None:
        self.stats[source].rejected += 1
        self.rejection_count += 1
        if len(self.rejections) < MAX_REPORTED_REJECTIONS:
            self.rejections.append({"source": source, "record": record_id, "reason": reason})


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _identifier(value: object) -> str | None:
    normalised = _text(value).lower()
    return normalised if _ID_PATTERN.fullmatch(normalised) else None


def _number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _read_csv(path: Path, required: tuple[str, ...]) -> list[dict[str, str]]:
    if not path.is_file():
        raise BuildError(f"missing source file: {path.name}")
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = [column for column in required if column not in (reader.fieldnames or ())]
        if missing:
            raise BuildError(f"{path.name} is missing columns: {', '.join(missing)}")
        return list(reader)


def _read_jsonl(path: Path) -> tuple[list[dict[str, object]], list[tuple[int, str]]]:
    if not path.is_file():
        raise BuildError(f"missing source file: {path.name}")
    records: list[dict[str, object]] = []
    malformed: list[tuple[int, str]] = []
    with path.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                malformed.append((line_number, "invalid_json"))
                continue
            if not isinstance(payload, dict):
                malformed.append((line_number, "invalid_record_shape"))
                continue
            records.append(payload)
    return records, malformed


def _normalise_disease(value: object) -> str | None:
    key = _text(value).lower().replace("_", "-").replace(" ", "")
    return _DISEASE_LABELS.get(key)


def _normalise_visit_type(value: object) -> str | None:
    key = _text(value).lower().replace("_", "").replace("-", "").replace(" ", "")
    return _VISIT_TYPES.get(key)


def build(
    source_dir: str | Path,
    db_path: str | Path,
    report_path: str | Path | None = None,
) -> dict[str, object]:
    """Load ``source_dir`` into a fresh SQLite database and return the data-quality report."""
    source_dir = Path(source_dir)
    db_path = Path(db_path)
    collector = _Collector()

    site_rows = _read_csv(source_dir / "sites.csv", REQUIRED_COLUMNS["sites.csv"])
    patient_rows = _read_csv(source_dir / "patients.csv", REQUIRED_COLUMNS["patients.csv"])
    visit_rows, malformed_visits = _read_jsonl(source_dir / "visits.jsonl")
    observation_rows, malformed_observations = _read_jsonl(source_dir / "observations.jsonl")

    collector.stats["visits.jsonl"].records = len(visit_rows) + len(malformed_visits)
    collector.stats["observations.jsonl"].records = len(observation_rows) + len(
        malformed_observations
    )
    for line_number, reason in malformed_visits:
        collector.reject("visits.jsonl", f"line {line_number}", reason)
    for line_number, reason in malformed_observations:
        collector.reject("observations.jsonl", f"line {line_number}", reason)

    sites = _collect_sites(site_rows, collector)
    patients = _collect_patients(patient_rows, {row["site_id"] for row in sites}, collector)
    visits = _collect_visits(visit_rows, {row["patient_id"] for row in patients}, collector)
    observations, missing, conversions, covered_slots = _collect_observations(
        observation_rows, {row["visit_id"] for row in visits}, collector
    )
    # Three planned measures per visit, per the schema and data/README.md. The database
    # cannot tell an explicit null from an absent source record: both are absent rows.
    expected_observations = 3 * len(visits)

    report: dict[str, object] = {
        "tables": {
            "sites": len(sites),
            "patients": len(patients),
            "visits": len(visits),
            "observations": len(observations),
        },
        "sources": {name: stats.as_dict() for name, stats in collector.stats.items()},
        "rejected_records": collector.rejection_count,
        "rejections": collector.rejections,
        "rejections_truncated": collector.rejection_count - len(collector.rejections),
        "expected_observations": expected_observations,
        "stored_observations": len(observations),
        "missing_observations": missing,
        "absent_observations": expected_observations - covered_slots,
        "unit_conversions": {"fvc_ml_to_l": conversions},
        "visits_by_type": _tally(visits, "visit_type"),
        "patients_by_disease_group": _tally(patients, "disease_group"),
        "patients_by_site": _tally(patients, "site_id"),
        "observations_by_measure": _tally(observations, "measure"),
    }

    _write_database(db_path, sites, patients, visits, observations)
    if report_path is not None:
        write_report(report_path, report)
    return report


def _collect_sites(rows: list[dict[str, str]], collector: _Collector) -> list[dict[str, str]]:
    stats = collector.stats["sites.csv"]
    accepted: dict[str, dict[str, str]] = {}
    for row in rows:
        stats.records += 1
        site_id = _identifier(row.get("site_id"))
        name = _text(row.get("site_name"))
        country = _text(row.get("country")).upper()
        if site_id is None:
            collector.reject("sites.csv", row.get("site_id"), "invalid_site_id")
            continue
        if not name or len(name) > 120:
            collector.reject("sites.csv", site_id, "invalid_site_name")
            continue
        if not (len(country) == 2 and country.isalpha()):
            collector.reject("sites.csv", site_id, "invalid_country")
            continue
        if site_id in accepted:
            stats.duplicates += 1
            collector.reject("sites.csv", site_id, "duplicate")
            continue
        accepted[site_id] = {"site_id": site_id, "site_name": name, "country": country}
    stats.accepted = len(accepted)
    return [accepted[key] for key in sorted(accepted)]


def _collect_patients(
    rows: list[dict[str, str]], known_sites: set[str], collector: _Collector
) -> list[dict[str, object]]:
    stats = collector.stats["patients.csv"]
    accepted: dict[str, dict[str, object]] = {}
    for row in rows:
        stats.records += 1
        patient_id = _identifier(row.get("patient_id"))
        site_id = _identifier(row.get("site_id"))
        if patient_id is None:
            collector.reject("patients.csv", row.get("patient_id"), "invalid_patient_id")
            continue
        if patient_id in accepted:
            stats.duplicates += 1
            collector.reject("patients.csv", patient_id, "duplicate")
            continue
        if site_id not in known_sites:
            collector.reject("patients.csv", patient_id, "unknown_site")
            continue
        age_text = _text(row.get("age_at_baseline"))
        if not age_text.isdigit() or not 18 <= int(age_text) <= 110:
            collector.reject("patients.csv", patient_id, "invalid_age_at_baseline")
            continue
        sex = _SEX_LABELS.get(_text(row.get("sex")).lower())
        if sex is None:
            collector.reject("patients.csv", patient_id, "invalid_sex")
            continue
        disease = _normalise_disease(row.get("disease_group"))
        if disease is None:
            collector.reject("patients.csv", patient_id, "invalid_disease_group")
            continue
        accepted[patient_id] = {
            "patient_id": patient_id,
            "site_id": site_id,
            "age_at_baseline": int(age_text),
            "sex": sex,
            "disease_group": disease,
        }
    stats.accepted = len(accepted)
    return [accepted[key] for key in sorted(accepted)]


def _collect_visits(
    rows: list[dict[str, object]], known_patients: set[str], collector: _Collector
) -> list[dict[str, str]]:
    stats = collector.stats["visits.jsonl"]
    accepted: dict[str, dict[str, str]] = {}
    seen_slots: set[tuple[str, str]] = set()
    for row in rows:
        visit_id = _identifier(row.get("visit_id"))
        if visit_id is None:
            collector.reject("visits.jsonl", row.get("visit_id"), "invalid_visit_id")
            continue
        if visit_id in accepted:
            stats.duplicates += 1
            collector.reject("visits.jsonl", visit_id, "duplicate")
            continue
        patient_id = _identifier(row.get("patient_id"))
        if patient_id not in known_patients:
            collector.reject("visits.jsonl", visit_id, "unknown_patient")
            continue
        visit_type = _normalise_visit_type(row.get("visit_type"))
        if visit_type is None:
            collector.reject("visits.jsonl", visit_id, "invalid_visit_type")
            continue
        if (patient_id, visit_type) in seen_slots:
            stats.duplicates += 1
            collector.reject("visits.jsonl", visit_id, "duplicate_patient_visit_type")
            continue
        try:
            visit_date = date.fromisoformat(_text(row.get("visit_date"))).isoformat()
        except ValueError:
            collector.reject("visits.jsonl", visit_id, "invalid_visit_date")
            continue
        accepted[visit_id] = {
            "visit_id": visit_id,
            "patient_id": patient_id,
            "visit_type": visit_type,
            "visit_date": visit_date,
        }
        seen_slots.add((patient_id, visit_type))
    stats.accepted = len(accepted)
    return [accepted[key] for key in sorted(accepted)]


def _collect_observations(
    rows: list[dict[str, object]], known_visits: set[str], collector: _Collector
) -> tuple[list[dict[str, object]], int, int, int]:
    stats = collector.stats["observations.jsonl"]
    accepted: dict[str, dict[str, object]] = {}
    seen_ids: set[str] = set()
    filled_slots: set[tuple[str, str]] = set()
    covered_slots: set[tuple[str, str]] = set()
    missing = 0
    conversions = 0
    for row in rows:
        observation_id = _identifier(row.get("observation_id"))
        if observation_id is None:
            collector.reject(
                "observations.jsonl", row.get("observation_id"), "invalid_observation_id"
            )
            continue
        # A repeated id is a duplicate even when the first copy was null or rejected.
        if observation_id in seen_ids:
            stats.duplicates += 1
            collector.reject("observations.jsonl", observation_id, "duplicate")
            continue
        seen_ids.add(observation_id)
        visit_id = _identifier(row.get("visit_id"))
        if visit_id not in known_visits:
            collector.reject("observations.jsonl", observation_id, "unknown_visit")
            continue
        measure = _text(row.get("measure")).lower()
        if measure not in {"fvc", "fvc_percent_predicted", "dlco_percent_predicted"}:
            collector.reject("observations.jsonl", observation_id, "invalid_measure")
            continue

        # A non-duplicate record with a known visit and a valid measure covers the
        # planned slot whether or not its value is usable (nulls never fill it).
        covered_slots.add((visit_id, measure))
        raw_value = row.get("value")
        if raw_value is None or (isinstance(raw_value, str) and not raw_value.strip()):
            # Missing is not invalid, and a null never fills the slot: a later real value wins.
            missing += 1
            continue
        value = _number(raw_value)
        if value is None:
            collector.reject("observations.jsonl", observation_id, "invalid_value")
            continue

        unit_key = _text(row.get("unit")).lower()
        if measure == "fvc":
            if unit_key in _MILLILITRES:
                value /= 1000.0
                conversions += 1
            elif unit_key not in _LITRES:
                collector.reject("observations.jsonl", observation_id, "invalid_unit")
                continue
            unit = "L"
            low, high = FVC_RANGE
        else:
            if unit_key not in _PERCENT:
                collector.reject("observations.jsonl", observation_id, "invalid_unit")
                continue
            unit = "%"
            low, high = PERCENT_RANGE
        if not low <= value <= high:
            collector.reject("observations.jsonl", observation_id, "value_out_of_range")
            continue
        # After validation, so a malformed row is never reported as a mere duplicate.
        if (visit_id, measure) in filled_slots:
            stats.duplicates += 1
            collector.reject("observations.jsonl", observation_id, "duplicate_visit_measure")
            continue
        accepted[observation_id] = {
            "observation_id": observation_id,
            "visit_id": visit_id,
            "measure": measure,
            "value": value,
            "unit": unit,
        }
        filled_slots.add((visit_id, measure))
    stats.accepted = len(accepted)
    return [accepted[key] for key in sorted(accepted)], missing, conversions, len(covered_slots)


def _tally(rows: list[dict[str, object]], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in rows:
        value = str(row[key])
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def _write_database(
    db_path: Path,
    sites: list[dict[str, str]],
    patients: list[dict[str, object]],
    visits: list[dict[str, str]],
    observations: list[dict[str, object]],
) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = db_path.with_name(db_path.name + ".tmp")
    temporary.unlink(missing_ok=True)
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(temporary)
        connection.executescript(SCHEMA_SQL)
        connection.executemany(
            "INSERT INTO sites (site_id, site_name, country) VALUES (?, ?, ?)",
            [(row["site_id"], row["site_name"], row["country"]) for row in sites],
        )
        connection.executemany(
            "INSERT INTO patients (patient_id, site_id, age_at_baseline, sex, disease_group)"
            " VALUES (?, ?, ?, ?, ?)",
            [
                (
                    row["patient_id"],
                    row["site_id"],
                    row["age_at_baseline"],
                    row["sex"],
                    row["disease_group"],
                )
                for row in patients
            ],
        )
        connection.executemany(
            "INSERT INTO visits (visit_id, patient_id, visit_type, visit_date) VALUES (?, ?, ?, ?)",
            [
                (row["visit_id"], row["patient_id"], row["visit_type"], row["visit_date"])
                for row in visits
            ],
        )
        connection.executemany(
            "INSERT INTO observations (observation_id, visit_id, measure, value, unit)"
            " VALUES (?, ?, ?, ?, ?)",
            [
                (row["observation_id"], row["visit_id"], row["measure"], row["value"], row["unit"])
                for row in observations
            ],
        )
        connection.commit()
        connection.close()
        connection = None
        os.replace(temporary, db_path)
    except BaseException:
        if connection is not None:
            connection.close()
        temporary.unlink(missing_ok=True)
        raise


def write_report(path: str | Path, report: dict[str, object]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def load_report(path: str | Path) -> dict[str, object]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def format_summary(report: dict[str, object]) -> str:
    """Render the report as the human-readable data-quality summary."""
    tables = report["tables"]
    sources = report["sources"]
    lines = [
        "Data quality summary",
        "====================",
        f"Rows loaded: sites={tables['sites']} patients={tables['patients']}"
        f" visits={tables['visits']} observations={tables['observations']}",
        f"Expected observations: {report['expected_observations']} (3 per visit)",
        f"Stored observations: {report['stored_observations']}"
        f" of {report['expected_observations']}",
        f"Explicit null observations: {report['missing_observations']}",
        f"Absent observations at existing visits: {report['absent_observations']}",
        f"Not stored: {report['expected_observations'] - report['stored_observations']}"
        f" ({report['missing_observations']} explicit null,"
        f" {report['absent_observations']} absent)",
        "A null slot later supplied by a real value is stored once, not counted as missing.",
        f"FVC converted from ml to L: {report['unit_conversions']['fvc_ml_to_l']}",
        f"Rejected records: {report['rejected_records']}"
        + (
            f" (first {len(report['rejections'])} listed)" if report["rejections_truncated"] else ""
        ),
        "",
        "Sources",
    ]
    for name, stats in sources.items():
        lines.append(
            f"  {name:<18} records={stats['records']:<5} accepted={stats['accepted']:<5}"
            f" rejected={stats['rejected']:<5} duplicates={stats['duplicates']}"
        )
    lines.extend(["", "Visits by type"])
    lines.extend(f"  {key:<10} {value}" for key, value in report["visits_by_type"].items())
    lines.extend(["", "Patients by disease group"])
    lines.extend(
        f"  {key:<10} {value}" for key, value in report["patients_by_disease_group"].items()
    )
    if report["rejections"]:
        lines.extend(["", "Rejections"])
        lines.extend(
            f"  {item['source']} [{item['record']}] {item['reason']}"
            for item in report["rejections"]
        )
    return "\n".join(lines)
