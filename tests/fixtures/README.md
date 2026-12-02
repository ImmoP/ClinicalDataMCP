# Test fixtures

## `clean/`

Small, hand-written, entirely valid source set: 2 sites, 4 patients, 6 visits and 18
observations. Tests assert exact row counts and aggregates against it, so **changing these
files means recomputing the expectations in `tests/test_etl.py`**.

Known facts:

- 2 IPF patients (p01, p02); FVC values 2.5, 2.4 (2400 ml), 3.1 → mean 2.6667 L
- 2 FVC milli-litre records (o04, o10) that must convert to 2.4 and 2.1 L
- 1 explicit missing observation (o05)

## `malformed/`

A superset of `clean/` plus deliberately bad records, one per rejection reason. Tests assert
the exact rejection counts. Nothing here is real patient data.
