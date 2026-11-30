- **`klt sim` deck-list `batch` requests get the whole-job ceiling check and
  a requested-vs-observed worker-pool diagnostic** (issue #8243, 2026-11-30,
  additive — `klt sim` `schema_version` unchanged): a `decks[]` submit ran
  none of the corner path's pre-submit ceiling assessment, so
  `batch.job_ceiling_check: "enforce"` was accepted, forwarded and ignored
  and an over-ceiling list was launched only to be killed with every unit
  `batch_job_timeout` — the exact failure the check exists to prevent,
  reached through the deck-list door, while `--batch-set` refused the same
  request. The one deck job is now assessed exactly as the `--batch-set`
  preflight assesses it (`unit_count: 1`, bound = the decks' serial worst
  case or the stated `batch.job_timeout_s`) before any S3 write: `enforce`
  refuses with `batch_job_ceiling_exceeded`, the default `warn` warns and
  submits, and the assessment rides the blocking report as
  `environment.remote.job_ceiling` (synthesized failure reports included)
  and the `--submit-only` payload as `job_ceiling` (no longer `null`).
  `--attach` still assesses nothing. Separately, a fleet runner whose `klt`
  predates the client ignores the forwarded `options.max_workers` and runs
  the list on its own default pool, silently; the worker's report carries
  the pool it used (`environment.max_workers`), so the client now compares
  it with the request after collection and, when they differ, adds
  `environment.remote.pool_diagnostic` (`code:
  "batch_max_workers_mismatch"`, `severity: "warning"`, `requested` /
  `observed`) plus a stderr warning — absent when the pools agree, when no
  `options.max_workers` was requested, or when the report has no pool.
  Evidence only; `status` is unchanged. Behaviour change to note: a `warn`
  deck split (`batch.max_units_per_job`) whose slice's serial bound exceeds
  the ceiling is now refused before any upload, as `--batch-set` already
  refused it, and a batch deck `--dry-run` refuses what the submit refuses.
  See `docs/cli/sim.md`, "Deck-list jobs and the fleet's whole-job ceiling".
