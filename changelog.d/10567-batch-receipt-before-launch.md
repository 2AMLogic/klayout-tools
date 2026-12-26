- **`klt sim --backend batch` records an unsharded job before paying for it**
  (#10567). The submit receipt (`batch-receipt.json`) is now written before the
  launch, with `state: "launching"`, instead of after it. When that write
  failed, on a full disk or a read-only artifacts directory, the paid job was
  on no record and a rerun with `--resume` launched a second one for the same
  corners. **Behaviour change:** such a run used to complete with a warning; it
  is now refused before anything is spent, with
  `error.code: "batch_receipt_unwritable"`. A launch refused for capacity
  leaves the directory as it was. After any other interrupted or failed launch,
  `--resume` checks the fleet for the recorded job, re-attaches to it if it
  runs, and otherwise launches that same job once. If the job's status cannot
  be read it stops with `error.code: "batch_job_status_unreadable"` instead of
  launching a job that may be running.
