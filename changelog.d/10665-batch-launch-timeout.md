- `klt sim` checks the job status and fleet inventory after a paid batch
  launch times out. Confirmed jobs continue normally. Unconfirmed launches
  report `batch_launch_unknown`, the original job ID, and recovery commands. Resume, `--batch-set`
  retries and interrupted clients keep that job ID and do not launch it again.
  The doubt is recorded before the paid command, so a failed write cannot undo
  it, and a job the fleet shows at work is never replaced. This also covers a
  client killed while the launch command runs: `--resume` used to launch such
  a job again after a grace period and no longer does. Run without `--resume`
  to submit afresh.
  (#10665)
