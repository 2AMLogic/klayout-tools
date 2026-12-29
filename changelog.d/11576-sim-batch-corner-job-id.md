- **A split `klt sim --backend batch` report says which job ran each corner**
  (#11576). A run split into several jobs (`batch.max_units_per_job`,
  `batch.job_ceiling_check: "split"` or `remote.hosts > 1`) recorded which
  shard job ran which units only in the `batch-shards.json` it drops once
  every shard has returned, and `environment.remote` named the jobs at run
  level alone, so a harness collecting the finished report could attribute a
  corner to its job only by parsing an `artifacts.log` path it had asked to
  keep. Every `corners[]` entry of a batch report now carries `job_id`, the
  job its report came from -- the one that ran it, or the one whose failure,
  timeout or interruption it reports. A corner no job returned a report for
  (a lost shard, one never launched, one held back for capacity or refused
  for credentials) has no `job_id` at all, so it can never read as a
  sibling's. A bare `--attach <job_id>` whose shard map is gone reads the
  job's submit receipt for the units it was sent and whether it launched:
  without one, its failed or timed-out rows name no job, and a receipt
  recording units the request cannot reproduce is refused. The field rides unchanged in `checkpoint.json`,
  `batch-complete.json` and a `--resume` / `--attach` report, so a corner
  reused from an earlier run keeps the job that ran it even when that job is
  absent from the final `fleet[]`; a completion record written before the
  field is reused with it absent, never inferred. Additive field only; no
  `schema_version` bump.
