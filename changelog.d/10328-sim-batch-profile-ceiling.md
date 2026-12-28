- `klt sim --backend batch` now exits with status 1 before upload or launch
  when an explicit `batch.max_job_seconds` exceeds the configured ceiling for
  the selected `sim` or `simlong` profile. The JSON error code
  `batch_image_profile_invalid` now covers this case, including on a
  fleet-backed `--dry-run`. A request at or below the ceiling still sets the
  client's pre-submit budget (#10328).
