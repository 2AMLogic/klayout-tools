- **`klt sim --dry-run` of an ihp-sg13g2 `monte_carlo.instances` request no
  longer fails on a host whose backend resolves to `remote`/`batch`**
  (#11404; additive -- a new report-level `diagnostics[]` entry and a text
  row, no `schema_version` bump). Instance-parameter mode is local-only, and
  that refusal fired even on a dry run, which forwards nothing, so a
  request-validation pass over a directory of such requests failed on
  fleet-only hosts (`KLT_SIM_BACKEND=batch`) and passed on workstations. A
  dry run now gates the request exactly as a `local` run gates it, exits 0
  and reports the same corner/seed expansion and `instance_mismatch` rows as a
  `local` dry run, whether the off-host backend came from `--backend`, the
  request's `backend` field or `$KLT_SIM_BACKEND`. The report's top-level
  `diagnostics[]` carries one `monte_carlo_instances_offhost` warning (with
  `backend`) quoting the refusal a real run raises, so a passing dry run never
  reads as "this will submit"; `--format text` prints each `diagnostics[]`
  entry as a `diagnostic:` row. Real runs are unchanged -- still refused
  before anything is staged or uploaded -- and so are request errors (a glob
  matching no instance, an unselected instance whose subcircuit declares no
  `mm_ok`), the batch dry-run preflights, and `klt sim --batch-set
  --dry-run`, whose all-or-nothing submit preflight still refuses the member.
  See `docs/cli/sim.md`, "Per-instance mismatch selection".
