"""Deterministic generator for the synthetic clinical research dataset.

Everything produced here is invented. The distributions are plausible by construction only:
they are not an epidemiological model and say nothing about real interstitial lung disease.
"""

from __future__ import annotations

import csv
import json
import random
from datetime import date, timedelta
from pathlib import Path

DEFAULT_SEED = 20240601
N_PATIENTS = 500

SITES = (
    ("s01", "Northgate Respiratory Centre", "NL"),
    ("s02", "Lakeside ILD Clinic", "NL"),
    ("s03", "Riverview Pulmonary Institute", "NL"),
)

# Deliberately uneven: "other ILD" is small enough to be a disclosure-control test case later.
DISEASE_COUNTS = (("IPF", 220), ("SSc-ILD", 180), ("HP", 88), ("other ILD", 12))

# Source spellings differ from canonical values on purpose; the ETL normalizes them.
DISEASE_SOURCE_LABELS = {"IPF": "IPF", "SSc-ILD": "SSc_ILD", "HP": "HP", "other ILD": "other"}
SEX_SOURCE_LABELS = {"female": "F", "male": "M"}

# Baseline FVC in litres by disease group. Plausible ranges, not clinical progression models.
FVC_BASELINE = {"IPF": 2.55, "SSc-ILD": 2.75, "HP": 2.95, "other ILD": 2.80}


def generate(out_dir: Path, seed: int = DEFAULT_SEED) -> dict[str, int]:
    """Write the four source files into ``out_dir`` and return record counts."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)

    sites = list(SITES)
    with (out_dir / "sites.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["site_id", "site_name", "country"])
        writer.writerows(sites)

    disease_pool = [name for name, count in DISEASE_COUNTS for _ in range(count)]
    if len(disease_pool) != N_PATIENTS:
        raise RuntimeError("DISEASE_COUNTS must sum to N_PATIENTS")
    rng.shuffle(disease_pool)

    patients: list[tuple[str, str, int, str, str]] = []
    visits: list[dict[str, object]] = []
    observations: list[dict[str, object]] = []

    for index in range(N_PATIENTS):
        patient_id = f"p{index + 1:04d}"
        site_id = sites[rng.randrange(len(sites))][0]
        age = rng.randint(40, 82)
        sex = "female" if rng.random() < 0.45 else "male"
        disease = disease_pool[index]
        patients.append(
            (patient_id, site_id, age, SEX_SOURCE_LABELS[sex], DISEASE_SOURCE_LABELS[disease])
        )

        baseline = date(2019, 1, 1) + timedelta(days=rng.randrange(1461))
        slope = rng.uniform(-0.22, -0.03)
        base_fvc = FVC_BASELINE[disease] + (0.45 if sex == "male" else 0.0) + rng.gauss(0, 0.35)
        predicted_fvc = (4.2 if sex == "male" else 3.4) - 0.015 * (age - 40)
        dlco_base = rng.gauss(62, 9)

        plan = [("baseline", baseline, 0.0)]
        if rng.random() >= 0.12:
            plan.append(("6_month", baseline + timedelta(days=182), 0.5))
            if rng.random() >= 0.06:
                plan.append(("12_month", baseline + timedelta(days=365), 1.0))

        for visit_type, visit_date, years in plan:
            visit_id = f"v{len(visits) + 1:06d}"
            visits.append(
                {
                    "visit_id": visit_id,
                    "patient_id": patient_id,
                    "visit_type": visit_type,
                    "visit_date": visit_date.isoformat(),
                }
            )

            fvc = min(max(base_fvc + slope * years + rng.gauss(0, 0.06), 0.6), 6.5)
            percent = min(max(100 * fvc / predicted_fvc, 10.0), 140.0)
            dlco = min(max(dlco_base - 2.5 * years + rng.gauss(0, 3), 10.0), 110.0)
            values = (
                ("fvc", fvc, 2, "L"),
                ("fvc_percent_predicted", percent, 1, "%"),
                ("dlco_percent_predicted", dlco, 1, "%"),
            )
            for measure, value, digits, unit in values:
                observation_id = f"o{len(observations) + 1:06d}"
                if rng.random() < 0.04:
                    observations.append(
                        {
                            "observation_id": observation_id,
                            "visit_id": visit_id,
                            "measure": measure,
                            "value": None,
                            "unit": unit,
                        }
                    )
                    continue
                if rng.random() < 0.03:
                    continue
                if measure == "fvc" and rng.random() < 0.15:
                    # Some sites export FVC in millilitres; the ETL converts to litres.
                    value = round(value * 1000)
                    unit = "ml"
                else:
                    value = round(value, digits)
                observations.append(
                    {
                        "observation_id": observation_id,
                        "visit_id": visit_id,
                        "measure": measure,
                        "value": value,
                        "unit": unit,
                    }
                )

    with (out_dir / "patients.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["patient_id", "site_id", "age_at_baseline", "sex", "disease_group"])
        writer.writerows(patients)

    _write_jsonl(out_dir / "visits.jsonl", visits)
    _write_jsonl(out_dir / "observations.jsonl", observations)

    return {
        "sites": len(sites),
        "patients": len(patients),
        "visits": len(visits),
        "observations": len(observations),
        "missing_observations": sum(1 for row in observations if row["value"] is None),
    }


def _write_jsonl(path: Path, records: list[dict[str, object]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
