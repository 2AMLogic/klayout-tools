- **`klt sim --backend batch` writes `batch-receipt-<job-id>.json` for a shard
  that a capacity retry pass or a `--resume` launched** (#11678; no
  `schema_version` bump). A shard whose first launch was refused
  (`batch_no_capacity`) and that `--capacity-retries` then launched
  (`had been submitted but never launched; launched it`), that a `--resume`
  of a `submitted` shard map entry launched, or that `--attach <shard map>`
  launched, finished with only `report.json`: only a first launch wrote its
  receipt. The receipt is now the first launch's, at the same per-job artifact
  location, under the submitted job id (never a replacement job): `job_id`,
  `unit_count`, `units_sha256`, `request_sha256` of the request the job was
  uploaded with (even when the resume changes client settings),
  `launched_at` for the launch that started the job, `allocation_confirmed` when the provisioner confirmed
  the instance, and `state` / `completed_at` on a terminal status. A shard
  that stays unlaunched writes none; a collection-only resume or attach
  launches nothing and leaves the receipts on disk as they were. An unsharded
  `--resume` that relaunches a `launching` receipt now also completes that
  receipt with the terminal state, instead of leaving it `state: null` beside
  its `launched_at`.
