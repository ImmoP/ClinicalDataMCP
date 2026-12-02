"""SQLite schema and the read-only connection helper.

The only writer is :func:`clinical_data_mcp.etl.build`. Runtime code must use
:func:`connect_readonly`, which opens the database with ``mode=ro`` so a model-facing process
cannot mutate it even if a query is crafted wrongly.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE sites (
    site_id   TEXT PRIMARY KEY,
    site_name TEXT NOT NULL,
    country   TEXT NOT NULL
);

CREATE TABLE patients (
    patient_id      TEXT PRIMARY KEY,
    site_id         TEXT NOT NULL REFERENCES sites (site_id),
    age_at_baseline INTEGER NOT NULL CHECK (age_at_baseline BETWEEN 18 AND 110),
    sex             TEXT NOT NULL CHECK (sex IN ('female', 'male')),
    disease_group   TEXT NOT NULL
        CHECK (disease_group IN ('IPF', 'SSc-ILD', 'HP', 'other ILD'))
);

CREATE INDEX idx_patients_site ON patients (site_id);
CREATE INDEX idx_patients_disease_group ON patients (disease_group);

CREATE TABLE visits (
    visit_id   TEXT PRIMARY KEY,
    patient_id TEXT NOT NULL REFERENCES patients (patient_id),
    visit_type TEXT NOT NULL CHECK (visit_type IN ('baseline', '6_month', '12_month')),
    visit_date TEXT NOT NULL,
    UNIQUE (patient_id, visit_type)
);

CREATE INDEX idx_visits_patient ON visits (patient_id);

CREATE TABLE observations (
    observation_id TEXT PRIMARY KEY,
    visit_id       TEXT NOT NULL REFERENCES visits (visit_id),
    measure        TEXT NOT NULL
        CHECK (measure IN ('fvc', 'fvc_percent_predicted', 'dlco_percent_predicted')),
    value          REAL NOT NULL,
    unit           TEXT NOT NULL CHECK (unit IN ('L', '%')),
    UNIQUE (visit_id, measure),
    CHECK ((measure = 'fvc' AND unit = 'L') OR (measure <> 'fvc' AND unit = '%'))
);

CREATE INDEX idx_observations_visit ON observations (visit_id);
CREATE INDEX idx_observations_measure ON observations (measure);
"""


SEX_VALUES = ("female", "male")
DISEASE_GROUPS = ("IPF", "SSc-ILD", "HP", "other ILD")
VISIT_TYPES = ("baseline", "6_month", "12_month")
MEASURE_UNITS = {"fvc": "L", "fvc_percent_predicted": "%", "dlco_percent_predicted": "%"}
FOLLOWUP_INTERVALS = ("6_month", "12_month")


def connect_readonly(path: str | Path) -> sqlite3.Connection:
    """Open an existing database read-only with foreign keys enforced."""
    connection = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection
