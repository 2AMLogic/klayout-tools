- **`klt sim --backend batch --resume` no longer pays for a second job when it
  cannot look up the first** (#10605). A throttled, denied or timed-out read of
  the recorded job's `job.json` was treated like a missing job, so the request
  was submitted again while the first job was running or finished. An unsharded
  resume now stops with `batch_job_lookup_failed` and names the job. A sharded
  resume keeps the job ID for a later retry, reports its units as `lost_shard`,
  and continues polling and collecting the other jobs. A confirmed missing
  shard gets one replacement job if it fits the job size limits and available
  hosts. Otherwise the resume regroups the outstanding units. A job held by a
  failed lookup keeps its host slot, and a job found gone only at dispatch waits
  for another `--resume` when its replacement would break those limits. On the
  next resume, a shard still interrupted past its grace can be regrouped to
  fit the current limits. A recovered shard keeps its original job ID. Single-job
  `--attach` reports the same lookup error for corner and deck-list requests.
