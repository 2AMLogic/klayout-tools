- **`klt sim --backend batch` records a launched job before announcing it**
  (#10562). The submit receipt (`batch-receipt.json`) is now written before
  the `launched; re-attach with ...` stderr line instead of after it. When that
  write failed for a reason other than a closed reader -- stderr redirected to
  a file on a full disk raises `ENOSPC` -- the client stopped with the paid job
  running and nothing on disk naming it, so a rerun with `--resume` launched a
  second job for the same corners. The run still stops on the stderr error,
  but the receipt is there and `--resume` re-attaches to the first job.
