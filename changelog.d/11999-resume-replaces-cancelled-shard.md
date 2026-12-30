- **`--resume` submits the units of a cancelled corner shard again** (#11999).
  A sharded `batch` `--resume` held a cancelled shard job for ever: every run
  reported its units `lost_shard`. It now submits them as a new job, once the
  fleet inventory lists no instance for the cancelled one. The diagnostic for a
  shard whose paid launch is unconfirmed now names the `klt sim --cancel`
  command for that job, instead of saying the cancel is refused.
