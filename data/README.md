# Synthetic data

Everything under `data/` is synthetic. It is generated from seeded scripts in this repository
and must never be replaced with real patient records.

## Status

M0: this directory contains only this README. Sources, build output and the SQLite file
appear in M1. Generated artifacts (`*.db`, `*.sqlite3`) are gitignored; only the generator
scripts and the schema are versioned.

## Strategy (M1)

Sources: CSV and JSON files with deliberately awkward shapes (wide PFT tables, coded
diagnoses, inconsistent date formats) so the ETL has real work to do.

Entities:

- patients: synthetic ID, age band, sex, region code, never a name or exact date of birth
- encounters: dates relative to a synthetic index date
- diagnoses: rare and interstitial lung disease codes (ILDs, sarcoidosis, IPF, etc.)
- pulmonary function tests: FVC, FEV1, DLCO with plausible correlation and missingness
- imaging findings: free-text-like synthetic notes, the prompt-injection test surface

Rules:

- Seeded and deterministic: the same seed produces byte-identical sources.
- Known cohort sizes are recorded in fixtures so aggregate tools can be checked exactly.
- Values stay in physiologically plausible ranges, with documented correlations; data is
  plausible, not clinically valid.
- No re-identification risk by construction, but the pipeline still exercises the
  suppression rules that real data would require.

## Non-goals

Clinical validity, epidemiological realism, or any use for inference about real populations.
