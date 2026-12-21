- **`klt sim --backend batch` accepts `batch.capacity`, `"spot"` or
  `"on-demand"`, the purchase model of every job of a run**
  (#10198; additive -- a new optional request key, a `capacity` field in
  `job.json` only for `"on-demand"`, `environment.remote.capacity` and
  `batch.capacity` in the dry-run report, no `schema_version` bump). Spot
  stays the default: an omitted key and an explicit `"spot"` stage nothing,
  as before. `"on-demand"` asks the fleet for capacity Spot cannot reclaim,
  at its on-demand rates and outside the Spot vCPU budget, so a long
  single-unit deck (`simlong`, `job_timeout_s: 7200`) is not lost to the
  reclaim that was observed 3997 s into one such run. The selection reaches
  each uploaded `job.json` -- shards and `--submit-only` alike -- and every
  `klt sim` batch report, each `fleet[]` / `shards[]` member included;
  `--attach` reports the capacity of the job's own persisted contract, never
  the local request's. The pre-submit instance-memory assessment asks the
  fleet's `admission` for the job's capacity and keeps its read cache per
  capacity. Any other value, `null` included, is refused before any S3
  write, dry run included, with `batch_capacity_invalid`. Other batch verbs
  do not select a capacity and are unchanged.
