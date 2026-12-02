# Data

Everything under `data/` is **synthetic**. It is produced by seeded generator code in
`src/clinical_data_mcp/synthetic.py` and must never be replaced with real patient records.

## Layout

| Path | Tracked | Contents |
| --- | --- | --- |
| `data/README.md` | yes | this document |
| `data/source/` | no | generated source files (`sites.csv`, `patients.csv`, `visits.jsonl`, `observations.jsonl`) |
| `data/build/` | no | `clinical.sqlite3` and `data_quality.json` |

Generated artifacts are gitignored: regenerate them with the commands below. The generator
is the source of truth, so a fresh checkout reproduces the dataset byte for byte.

```bash
uv run python -m clinical_data_mcp generate            # seed 20240601
uv run python -m clinical_data_mcp build
uv run python -m clinical_data_mcp report
```

Default seed: **20240601** (`--seed` overrides). The same seed always produces identical
source files; `tests/test_etl.py::test_generation_is_deterministic` enforces this.

## Source files

### `sites.csv` — CSV, UTF-8, header row

`site_id`, `site_name`, `country`. Three fictional sites; `country` is an ISO-3166 alpha-2
code. The generator emits no leading/trailing whitespace, but the ETL trims and normalises
regardless, because real exports do not.

### `patients.csv` — CSV, UTF-8, header row

`patient_id`, `site_id`, `age_at_baseline`, `sex`, `disease_group`.

- `patient_id`: synthetic, `p` + 4 digits.
- `age_at_baseline`: integer years, 40–82 at generation; ETL accepts 18–110.
- `sex`: `female` / `male`.
- `disease_group`: `IPF`, `SSc_ILD`, `HP`, `other`. **Source spelling differs from the
  canonical stored value** (`SSc_ILD` → `SSc-ILD`, `other` → `other ILD`) so the
  normalisation path is exercised on every build.

### `visits.jsonl` — JSON Lines, one object per line

`visit_id`, `patient_id`, `visit_type`, `visit_date`.

- `visit_type`: `baseline`, `6_month`, `12_month`.
- `visit_date`: ISO-8601 `YYYY-MM-DD`.

### `observations.jsonl` — JSON Lines

`observation_id`, `visit_id`, `measure`, `value`, `unit`.

- `measure`: `fvc`, `fvc_percent_predicted`, `dlco_percent_predicted`.
- `value`: number, or `null` meaning **observed as missing**.
- `unit`: `L` or `ml` for FVC; `%` for the percent-predicted measures.

An observation that is absent from the file means *not collected*; an observation present
with `null` means *collected and missing*. The ETL counts the latter and stores neither.

Duplicate policy at a glance: a repeated `*_id`, or a second record for the same
`(visit_id, measure)`, is a duplicate. First occurrence wins, in file order, and duplicates are
counted as both `duplicates` and `rejected` so `records = accepted + rejected` always holds.
A duplicate of a `null` or an already-rejected record is still a duplicate. Validation runs
before the slot check, so a malformed record is never mislabelled as a duplicate.

## Deliberate edge cases

The generator bakes these in so downstream milestones have something to test against:

| Case | How it appears |
| --- | --- |
| Missing follow-up | ~12% of patients have no 6-month visit; ~6% of those have no 12-month visit |
| Missing observation | 4% of planned observations written with `value: null` (174 records with the default seed) |
| Unit heterogeneity | 15% of FVC observations exported in `ml` (186 records with the default seed) |
| Small subgroup | `other ILD` holds only 12 patients, for later disclosure-control tests |
| Visit absence | Some patients stop early, so visit counts are not 3 × patients |

Malformed and duplicate records are **not** in the generated dataset: clean source data would
otherwise fail its own ETL. They live in `tests/fixtures/malformed/`, which is a superset of
`tests/fixtures/clean/` plus one record per rejection reason. See
`tests/fixtures/README.md`.

## Measured dataset (default seed, 20240601)

| Table | Rows |
| --- | --- |
| sites | 3 |
| patients | 500 |
| visits | 1350 (500 baseline, 440 6-month, 410 12-month) |
| observations | 3754 |

| Disease group | Patients |
| --- | --- |
| IPF | 220 |
| SSc-ILD | 180 |
| HP | 88 |
| other ILD | 12 |

By site: s01 180, s02 162, s03 158. Milli-litre conversions: 186. Rejections on the clean
dataset: 0.

### Observation accounting (default seed)

Three measures are planned for every existing visit, so 1350 visits plan 4050 observation
slots:

| Slots | Count | Source |
| --- | --- | --- |
| Stored observations | 3754 | accepted rows in `observations` |
| Explicit null observations | 174 | source records with `"value": null`, not inserted |
| Absent observations | 122 | planned slots with no source record at all |
| **Total planned** | **4050** | 3 × 1350 visits |

The ETL keeps the null and absent counts apart in `data_quality.json`
(`missing_observations`, `absent_observations`), but the normalized database cannot: both are
simply an absent row. Only the combined 296 missing observations at existing visits are
recoverable from SQLite, which is why `data_quality_summary` reports
`explicit_null_split_available: false`.

Missing visits are a separate matter. 60 patients have no 6-month visit and 90 have no
12-month visit, so a patient can have fewer than three visits and therefore fewer planned
slots. Neither count is a missing measurement.

## What these distributions are not

They are plausible by construction and nothing more. They are **not** an epidemiological
model, do not reproduce real incidence, prevalence, survival or progression, and are not
clinically validated. No inference about real patients or populations may be drawn from them.
