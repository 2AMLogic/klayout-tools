- **`klt drc --backend batch` refuses an over-ceiling `--batch-timeout-s`
  before submitting, instead of warning and launching a job the fleet kills**
  (#9787): the job bound (`--batch-timeout-s` plus the 120 s batch overhead)
  is compared with the fleet's whole-job ceiling (`max_job_seconds`: 3600 s by
  default, so at most 3480 s with those defaults; the effective limit follows
  the fleet's configuration) before any S3 write. Above it the run now exits
  `1` with `error.code: batch_job_ceiling_exceeded`, naming the ceiling, its
  source and the largest admissible value. It used to print a warning and
  submit, and the job was killed at the ceiling with no report (the
  `--batch-timeout-s 7000` run reported in #9783). A bound equal to the
  ceiling is still submitted, and a higher configured ceiling still admits a
  longer timeout; the report's `environment.remote.job_ceiling.check` now
  reads `"enforce"` there. `klt extract` and `klt sim` keep warning by
  default. No `schema_version` bump.
