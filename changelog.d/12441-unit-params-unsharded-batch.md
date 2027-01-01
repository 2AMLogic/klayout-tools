- **`klt sim` delivers `corners.units[].params` to an unsharded `remote`/`batch`
  job as expanded points** (#12441). A runner before `klt` 0.10.11 refuses the
  `params` key of a raw `corners.units` record, so a single job launched and
  then failed there with `corners.units[0] has unknown key(s) params` while the
  same request sharded with `--hosts N` ran. When any record has a `params` key,
  an empty map included, the client now expands the list and ships its points
  for a single job too: a blocking run, `--submit-only` and each `--batch-set`
  member. The report is unchanged: the same `corner_id`s in record order with
  each unit's `params` echoed. A list with no `params` key and the crossed
  `corners.params` axis are forwarded as before. `--submit-only` now applies the
  same rule as a blocking run, so it also ships the derived seeds for a
  non-default `monte_carlo.seed_scope` or `seed_mode` and for a declared
  `mismatch_scale`.
