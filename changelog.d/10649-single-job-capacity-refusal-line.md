- **`klt sim` reports a single job's capacity wait while it waits** (issue
  #10649, additive -- stderr only, no `schema_version` bump). A one-job launch
  (`--submit-only`, the blocking one-job path, an unsplit deck list, a
  command list) that was refused under `--wait-for-capacity` /
  `batch.capacity_wait_s` retried `launch` in silence: the provisioner's
  reason, actionable from the first attempt, appeared only after the whole
  budget was spent, and never when a later retry launched the job. Each
  refusal the launch is about to wait out now prints one stderr line before
  its backoff, `klt sim: waiting for capacity: job <job id>: launch refused
  [<code>] -- <the provisioner's reason>; attempt <n>, <left>s of <budget>s
  capacity wait left`: on the first refusal, again when the reason changes,
  and otherwise at the sharded heartbeat's interval. Unprintable characters
  in the reason become spaces, a reason over 2000 characters loses its
  middle, and a line that cannot be written (stderr's reader has gone) is
  dropped without ending the wait. Stdout and the JSON contract are
  unchanged. See `docs/cli/sim.md`, "Capacity refusal and
  `batch_no_capacity`".
