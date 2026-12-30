- **An incomplete sharded `klt sim` batch run that `--resume` cannot finish
  now says to use `--attach`** (#12042). For a deck with a worker-read
  `.include` or a worker-resolved `.lib`, a run with an unlaunched, unfinished
  or lost shard reports `environment.remote.recovery_action:
  "attach_shard_map"`, and stderr names a plain `--attach <batch-shards.json>`
  with the same request and `-o` in place of `--resume`, which refuses that
  shard map. Verifiable decks are unchanged.
