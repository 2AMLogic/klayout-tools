- **`klt signoff --attest` names the fleet jobs behind a command**
  (#11686). A declared `command` check that is a wrapper around
  `klt sim --backend batch` kept only the wrapper's exit status: the job id,
  the fleet runner's own klt version and `runner_compatibility` lived in the
  child's `--report-out` and `batch-receipt.json`, which the wrapper writes
  to a scratch directory it removes before it exits, so nothing tied a
  passing check to a fleet job and a tool pin bump could not show that the
  runner had accepted the client version. Every declared launch now hands
  its command an empty directory as `$KLT_BATCH_JOB_LEDGER`; each `klt` the
  command runs appends every batch job it publishes there, with the unit
  count a `klt sim` job was submitted with and the runner identity a
  collection reads from its outputs, and the command's check carries them as
  an additive `batch_jobs` list in the live `--format json` result:
  `"batch_jobs": [{"job_id": "klt-sim-…", "unit_count": 12,
  "runner_klt_version": "0.10.0", "runner_compatibility": "match",
  "client_klt_version": "0.10.0"}]`. A failing or timed-out command still
  names a job it had published, every shard of a split run is listed, a job
  an `--attach` or `--resume` only re-attaches to is not, and the runner
  fields stay `null` until a collection read the job's outputs rather than
  being guessed. The field is live-only, like `duration_s`: the `-o` envelope and
  the `--check` diff are unchanged, and `status` and the exit codes never
  depend on it. A child running a klt without this support records nothing,
  the ledger holds no bucket name or account id, and a ledger that cannot
  be made or read warns at most.
