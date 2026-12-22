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
