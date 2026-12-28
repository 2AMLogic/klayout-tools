- **Batch simulation reports worker-skipped corners as resumable** (#10998).
  A `batch` run that ends with `budget_exceeded`, `orphaned` or
  `timeout_budget_unreachable` corners outstanding now sets
  `environment.remote.resumable: true` with `unrun_units` (which now counts
  every corner that never ran, worker skips included) and `shard_map`, and
  prints one `--resume` hint naming the limit to raise first. A fail-fast-probe
  abort no longer writes `batch-complete.json` or drops the checkpoint and
  shard map, so raising `options.timeout_s` and resuming grades only the
  skipped corners.
