- **Batch simulation retries skipped corners on `--resume`** (#10602).
  After a worker reports `budget_exceeded` or `orphaned`, single-job and
  sharded sweeps reuse the finished corners and submit only the outstanding ones.
