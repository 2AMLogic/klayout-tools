- **`klt sim --backend batch --resume` no longer pays for another job while the
  first is still running, for a deck with an `.include` the worker reads**
  (#10652). An include under `models.pdk_root` or `$PDK_ROOT` cannot be verified
  on the submitting host, so the submit receipt never matched and every
  `--resume` of an unsharded request launched one more job. `--resume` now reads
  the recorded job's status first. Unless that job has finished, it launches
  nothing and fails with `resume_fingerprint_mismatch`, naming the job and how
  to copy its files. The same holds for each member of a `--batch-set`. Once the
  job has finished, `--resume` submits a new one as before.
