# Schema

SQLite, defined in `src/clinical_data_mcp/schema.py`. Built by
`clinical_data_mcp.etl.build`; read-only from every other process.

```
sites ──< patients ──< visits ──< observations
 1         1           1          1
site_id   patient_id  visit_id   observation_id
```

| Table | Primary key | Foreign keys | Unique constraints |
| --- | --- | --- | --- |
| `sites` | `site_id` | — | — |
| `patients` | `patient_id` | `site_id` → `sites` | — |
| `visits` | `visit_id` | `patient_id` → `patients` | (`patient_id`, `visit_type`) |
| `observations` | `observation_id` | `visit_id` → `visits` | (`visit_id`, `measure`) |

Indexes: `patients(site_id)`, `patients(disease_group)`, `visits(patient_id)`,
`observations(visit_id)`, `observations(measure)`.

Value constraints, enforced by `CHECK`:

- `patients.age_at_baseline` between 18 and 110; `sex` in (`female`, `male`);
  `disease_group` in (`IPF`, `SSc-ILD`, `HP`, `other ILD`).
- `visits.visit_type` in (`baseline`, `6_month`, `12_month`).
- `observations.measure` in (`fvc`, `fvc_percent_predicted`, `dlco_percent_predicted`).
- `observations.unit`: `L` for `fvc`, `%` for the percent-predicted measures. FVC is always
  stored in litres, so aggregates never need a unit column check.

Notes for M2 aggregates:

- One row per (visit, measurement); a missing measurement is an **absent row**, not a row
  with `NULL`. Queries count rows, never filter `value IS NOT NULL`.
- The database cannot distinguish an explicit-null source record from a planned observation
  that never appeared in the source; both become absent rows. M2 reports them as one combined
  `missing_observations_at_existing_visits` count and says so.
- Visits are uneven per patient by design; join through `visits` when counting per visit.
- `visit_date` is TEXT `YYYY-MM-DD` for portability. Prefer `visit_type` for visit-level
  grouping; date arithmetic is available via SQLite date functions but is not needed yet.
- Foreign keys are enforced on the write connection during the build and on every
  `connect_readonly` connection. SQLite enables them per connection, so a raw
  `sqlite3.connect()` in a future tool must also set the pragma.
