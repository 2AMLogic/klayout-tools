- **A stated `batch.job_timeout_s` now walls a `decks[]` batch job** (issue
  #8993, behavior fix — `klt sim` `schema_version` unchanged, no JSON field
  added): for a deck-list request on `backend: batch`, the job's `job.json`
  `timeout_seconds` was always the serial bound (`sum(decks[].timeout_s)`
  + 120 s), whatever `batch.job_timeout_s` said, while the pre-submit
  ceiling assessment (`environment.remote.job_ceiling.job_bound_s`) and the
  default `batch.poll_timeout_s` already used the stated bound. Stating it
  to loosen a too-tight serial bound did nothing — the job was still killed
  at the serial bound while the poll budget waited for the longer stated
  one — and stating it to tighten left the wall unenforced. The deck job
  now carries the stated bound as its `timeout_seconds`, exactly as a
  corner request's job does; the fleet harness still clamps it down to its
  own ceiling, never up. Unset, the serial bound is unchanged. Every shard
  of a split deck list carries the same stated bound.
