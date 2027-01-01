- **`klt sim` delivers `corners.units[].params` to an unsharded `remote`/`batch`
  job as expanded points** (#12441). A runner before `klt` 0.10.11 refuses the
  `params` key of a raw `corners.units` record, so a single job launched and
  then failed there with `corners.units[0] has unknown key(s) params` while the
  same request sharded with `--hosts N` ran. When any record has a `params` key,
  an empty map included, the client now expands the list and ships its points
  for blocking runs, `--submit-only` and each `--batch-set` member. The report
  keeps the same `corner_id`s in record order and echoes each unit's `params`.
  `--submit-only` now also ships the derived seeds for a non-default
  `monte_carlo.seed_scope` or `seed_mode` and for a declared `mismatch_scale`.
  On single jobs and shards alike, a nonempty `params` or `options` map on any
  expanded point requires a worker running `klt` 0.8.0 or later. The job stops
  before simulation if the version is older or unreadable, even under `"warn"`.
