- **`klt sim --backend batch --resume` no longer pays for a second job when it
  cannot look up the first** (#10605). A throttled, denied or timed-out read of
  the recorded job's `job.json` was treated like a missing job, so the request
  was submitted again while the first job was running or finished. An unsharded
  resume now stops with `batch_job_lookup_failed` and names the job. A sharded
  resume keeps the job ID for a later retry, reports its units as `lost_shard`,
  and continues polling and collecting the other jobs. A confirmed missing
  shard gets one replacement job for its outstanding units, or is split when
  that job would exceed `max_units_per_job` or the whole-job ceiling. Single-job
  `--attach` reports the same lookup error for corner and deck-list requests.
