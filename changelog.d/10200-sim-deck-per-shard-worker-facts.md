- **Split `klt sim` deck-list reports retain per-job worker and launch facts**
  (#10200, additive JSON fields). Each `environment.remote.shards[]` entry
  now carries its own `remote` block, including instance type, elapsed time,
  runner identity, worker environment (including engine banner, CPU model
  and PDK stamp), and the shard's own `job_ceiling` assessment. A new shard
  map records the ceiling and observed `capacity_wait` per shard, so
  `--attach <shard map>` recovers those facts, including the original wait
  source, elapsed wait and attempts. `--attach <job id>` still omits the
  wait. Older maps leave the launch facts unknown, and
  `--collect-partial` reports available job status for unfinished shards
  with uncollected worker observations left null.
