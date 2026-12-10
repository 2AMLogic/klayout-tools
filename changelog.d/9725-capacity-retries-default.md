- **`klt sim` retries a sharded batch run's capacity-refused shards by
  default** (#9725; `batch.capacity_retries` / `--capacity-retries` default
  to `3` instead of `0` -- a behaviour change for a caller that relied on
  the old default). A sharded `--backend batch` request whose shards were
  refused with `batch_no_capacity` / `batch_concurrency_cap` while the
  request's own earlier shards held the shared vCPU budget reported those
  shards `lost_shard` once their `--wait-for-capacity` budget was spent,
  although that budget was about to free up as the earlier shards finished.
  The in-invocation retry that recovers exactly this case (#5567) existed
  but was off unless the caller passed `--capacity-retries N`. It is now on:
  an unset `capacity_retries` re-runs only the capacity-refused shards, once
  every other shard is terminal, in up to `3` further passes with doubling
  backoff (5 s, 10 s, 20 s), each with a fresh `capacity_wait_s` budget, and
  splices them in by shard index, so the report is that of a run that never
  lost them. Shards lost for any other reason are never retried, a run with
  no refusal makes no extra pass, and an unsharded single job is unchanged.
  A run whose shards stay refused now reports them lost up to 35 s of
  backoff plus one `capacity_wait_s` budget per wave of refused shards in each
  pass later -- three budgets in all, but under a `max_concurrent_jobs` cap
  below the shard count a pass re-launches `max_concurrent_jobs` shards at a
  time (three shards refused for good, cap 1, `capacity_wait_s` 10: 30 s
  becomes 155 s); `--capacity-retries 0` or `batch.capacity_retries: 0`
  restores the single-pass behaviour, and on `--batch-set` an explicit
  `--capacity-retries N` (`0` included) now also sets each sharded member's
  pass count. A `--batch-set` member whose shard is waiting on such a pass is
  no longer ended as `not_launched` when its `--wait-for-capacity` budget
  runs out; it keeps running to its recovered report. The `--batch-set`
  member-level re-submit (a request that raises a capacity code) keeps its
  default of `0`. `klt sim --help` and `docs/cli/sim.md` state the new
  default.
