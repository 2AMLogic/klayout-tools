- **`klt sim --backend batch --resume` no longer pays for a second job when it
  cannot look up the first** (#10605). A throttled, denied or timed-out read of
  the recorded job's `job.json` was treated like a missing job, so the request
  was submitted again while the first job was running or finished. An unsharded
  resume now stops with `batch_job_lookup_failed` and names the job. A sharded
  one collects the other finished shards and reports the affected units as
  `lost_shard`. Either way nothing is launched for that job, and the next
  `--resume` collects it. A job that is confirmed missing is still submitted
  again. `--attach` reports the same new code.
