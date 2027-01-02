- **`klt sim` warns when a timed-out paid launcher may still be running**
  (#12619). On POSIX, if the supervisor stalls during cleanup, stderr names
  the job and local launcher PID. A split run also records the warning in
  that job's `batch-shards.json` row. Until the fleet confirms the launch,
  `--resume` keeps the original job ID and makes no further paid attempt.
