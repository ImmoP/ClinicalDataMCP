# Test fixtures

## `clean/`

Small, hand-written, entirely valid source set: 2 sites, 4 patients, 6 visits and 18
observations. Tests assert exact row counts and aggregates against it, so **changing these
files means recomputing the expectations in `tests/test_etl.py`**.

Known facts:

- 2 IPF patients (p01, p02), 3 IPF visits, mean FVC % predicted (70 + 82 + 68) / 3
- 2 FVC milli-litre records (o04, o10) that must convert to 2.4 and 2.1 L
- 1 explicit missing observation (o05), followed by o19 with a real value for the same
  (visit, measure) slot, which must still be stored

## `malformed/`

A superset of `clean/` plus deliberately bad records, one per rejection reason, and duplicates
of three kinds: an accepted record (o01), a null record (o05) and an invalid record (o22), all
of which must be reported as `duplicate`. Tests assert the exact rejection counts: 23 rejections
across 4 sources, 7 of them duplicates. Nothing here is real patient data.
