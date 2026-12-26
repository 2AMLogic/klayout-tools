- **`klt sim --resume --hosts N` no longer pays for new jobs while the one
  job an earlier run recorded is still running** (#10663; no `schema_version`
  bump). An unsharded `batch` run records its job in `batch-receipt.json`,
  but a `--resume` that raised the host count took the shard path, which
  reads only `batch-shards.json`: it opened a fresh map and launched one new
  job per shard while the recorded job was still running the same corners,
  which were then billed twice and the first job left uncollected. With no
  shard map on disk, the resume now follows the job the receipt names when it
  covered exactly the units about to be dispatched: a `done` job is
  collected, a live one, or one whose `status.json` cannot be read, is
  polled, and nothing is submitted or launched. A receipt still in
  `launching` also follows the recovery rules from #10567: a job that never
  started is launched under its recorded id, and the result of that launch
  is reported before any replacement is considered. The report's
  `environment.remote.fleet[]` holds that one job with `resumed: true` and
  its run summary counts the job's launch from the receipt; no shard map is
  written, so every further `--resume` follows the same job. The count may be
  raised by `--hosts`, `--max-units-per-job` or an edit to `remote.hosts`,
  `batch.max_units_per_job` or `batch.job_ceiling_check` in the request file:
  the receipt gains `units_request_sha256`, a digest of the request without
  these fields, and `--resume` compares that. A throttled job lookup or
  malformed status names the recorded job and leaves it available for retry.
  Older receipts retain their launch evidence when only the host setting
  changes. If a prior grouping value cannot be recovered, matching units and
  deck block a replacement until the recorded job reaches a terminal state.
  An unreadable local receipt or an inconclusive output transfer stops
  dispatch. Replacing a Spot-interrupted job requires a fresh readable status
  after its grace period. A confirmed missing or invalid terminal report can
  be replaced, but a report that fails the runner option-echo or
  staged-netlist check keeps that diagnosis and is not. New `error.code`
  values: `batch_receipt_unreadable`, `batch_report_invalid` and
  `batch_outputs_missing` (the last names a previously codeless error). The
  run summary counts the original launch even when its
  units are dispatched again as shards.
  Only a job that cannot be
  followed (never submitted, outputs gone, terminally `failed`, killed at the
  fleet's job ceiling with no unit recovered, or still `interrupted` past its
  grace) hands the units to the shard dispatch, which submits each exactly
  once under the new host count. A retained shard
  map still takes precedence. A receipt written before #7208 (no
  `units_sha256`) is never reused by the shard path, but refuses it while its
  job may be running. Units a ceiling-killed job completed are recovered after
  regrouping, and a failed download or install of them stops dispatch. A
  `done` job's report covering only some requested corners is
  `batch_report_invalid`, and a worker error envelope is reported as failed
  corners carrying its message. See `docs/cli/sim.md`,
  "Waiting, job id, and re-attaching".
