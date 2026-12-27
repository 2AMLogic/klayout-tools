- **A `klt sim --submit-only` client that is stopped before the launch answers
  now leaves a record of the job it staged** (#10745): before its first upload,
  a single-job submit (corners or a deck list) writes
  `batch-submit-<job-id>.json` into the artifacts directory with the job id, the
  request digest and the start time. After a successful launch, `klt` removes
  it once `batch-receipt.json` names the same job. A submit that ends in an error, such as
  `batch_no_capacity`, keeps it. A record that cannot be written and synced to
  disk refuses the submit before any upload (`batch_submit_record_unwritable`).
  For a deck list, the record also covers the upload before the pre-launch
  receipt is written, including in the default `.klt/sim` directory.
  The legs of `klt pex --submit-only` are submitted the same way.
  The new `--submit-token TOKEN` stores a name of the caller's choosing with the
  staged job, and `--job-status` returns it as `submit_token`, so the job can be
  tied to its submission when the submitting host is gone. `--job-status` makes
  one more read (a `head-object` of `job.json`) for a job that has a
  `status.json`. The receipt, the `--submit-only` payload, `request_sha256` and
  the body of `job.json` are unchanged.
