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

## `research/`

Small, hand-written, entirely valid source set for the M2 aggregate tools: 2 sites, 5 patients,
10 visits and 26 stored observations. It deliberately contains one explicit null observation
(`o05`, at v02), three absent planned slots (v02's `dlco_percent_predicted`, v07's
`fvc_percent_predicted`, v09's `dlco_percent_predicted`) and one milli-litre FVC export
(`o09`, 3100 ml → 3.1 L). Not every patient has every follow-up visit, so absent visits and
missing measurements can be told apart.

Changing these files means recomputing the expectations in `tests/test_research.py`.
