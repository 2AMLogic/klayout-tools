- `klt sim` checks the job status and fleet inventory after a paid batch
  launch times out. Confirmed jobs continue normally. Unconfirmed launches
  report `batch_launch_unknown`, the original job ID, and recovery commands. (#10665)
