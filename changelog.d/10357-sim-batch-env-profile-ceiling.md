- `klt sim --backend batch` now exits with status 1 before upload or launch
  when `$KLT_BATCH_MAX_JOB_SECONDS` supplies the job budget and exceeds the
  configured ceiling for the selected `sim` or `simlong` profile, as it
  already did for an explicit `batch.max_job_seconds`. The JSON error code is
  `batch_image_profile_invalid`, including on a fleet-backed `--dry-run`, and
  the message names the variable, its value, the profile and its limit. A
  value at or below the ceiling still sets the client's pre-submit budget
  (source `env`), and a valid request value still takes precedence. Hosts
  that export the variable above the fleet's limit should lower or unset it
  (#10357).
- Only a submission or a dry run is compared with that ceiling. `--attach`,
  `--job-status`, `--cancel`, `--list-jobs` and collection of finished shards
  work with a budget above it, whether it comes from the variable or the
  request, so submitted jobs stay collectable. A `--resume` with units still
  to dispatch is refused, even if their jobs are still running (#10357).
