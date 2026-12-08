- **`klt sim` batch: `job_ceiling` is sized by the largest shard a
  `max_units_per_job` / `job_ceiling_check: "split"` split actually
  submits** (issue #9355). The planner assessed the request by its requested
  `remote.hosts` and only then raised the job count to fit the cap, so the
  assessment still described the unsplit request: three units at
  `options.timeout_s: 1500` with `--max-units-per-job 2` ran as a 2-unit and
  a 1-unit job, yet `environment.remote.job_ceiling` (the blocking report,
  `--dry-run` and the `--batch-set` preflight alike) reported
  `job_unit_count: 3`, `job_bound_s: 4620`, `exceeds_ceiling: true` and a
  `warning` -- a false positive against a 3600 s ceiling for jobs that each
  fit, on every cap-only run that did not also set `remote.hosts`. Once the
  split raises the job count above `remote.hosts`, the assessment is now
  re-assessed by that plan's largest shard (`job_unit_count: 2`,
  `job_bound_s: 3120`, `exceeds_ceiling: false`, no `warning`); an explicit
  cap that still leaves a shard over the ceiling keeps `exceeds_ceiling:
  true` with the warning restated for that shard (#4982), and a stated
  `batch.job_timeout_s` bound is unit-count-independent and unchanged.
  `unit_count`, `split`, `effective_hosts`, `image_profile` and
  `instance_memory` are as before, and no field is added or removed; the
  `--dry-run --format text` plan line carries the same per-shard bound.
  See `docs/cli/sim.md`, "Three budgets, and the fleet's whole-job ceiling".
