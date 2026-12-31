- **A batch upload that fails before launch can leave a local record**
  (#12372): with `$KLT_BATCH_UPLOAD_FAILURE_DIR` naming an existing directory,
  each job whose input copy or `job.json` publication fails for good appends
  one JSON line (`failed_at`, `job_id`, `stage`, `reason`) to
  `batch-upload-failures.jsonl` there. Best effort; the CLI error and exit
  status are unchanged.
