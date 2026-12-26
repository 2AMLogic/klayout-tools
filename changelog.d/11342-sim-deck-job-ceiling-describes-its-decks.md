- **The `job_ceiling` block of a `klt sim` deck list on `batch` now describes
  the decks in the job** (#11342). A `decks[]` request reported its job as one
  unit: `unit_count: 1`, `job_unit_count: 1`, `per_unit_timeout_s` equal to
  the sum of the decks' `timeout_s` and `max_units_per_job: 1`, in a
  `--dry-run` report, a `--submit-only` payload, the blocking report's
  `environment.remote.job_ceiling` and each shard's own block of a split
  list. A 45-deck list at `timeout_s: 60` read as one unit budgeted 2700 s.
  These fields now carry the corner meaning: `unit_count` and `job_unit_count`
  are the decks in the assessed job (45, or the slice length per shard),
  `per_unit_timeout_s` is the largest `timeout_s` among them (60; never the
  sum) and `max_units_per_job` is the number of such decks that fit the
  ceiling (58). Under `batch.job_timeout_s` they are the deck count, the
  largest timeout, and the deck count or `0`. `job_bound_s`, `exceeds_ceiling`,
  `recommended_hosts`, `split` / `effective_hosts`, the warning texts, the
  slices submitted, `job.json`'s `timeout_seconds` and every refusal are
  unchanged, and a corner request's block is untouched. Shard maps written
  earlier keep the values recorded at their submit.
