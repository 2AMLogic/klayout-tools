- **A split corner `--submit-only` launches its shards up to the launch limit at
  once** (#12300). It used to launch one shard after another, so a grid took one
  launch time per shard to hand off; it now takes about `shards / limit`
  (`$KLT_BATCH_MAX_LAUNCHES`, 4 on a host with 8 CPUs or more). A failed or
  interrupted submit names every unfinished shard and the retained map, and a
  SIGINT or SIGTERM also ends an upload that is under way. A repeat
  submit that cannot confirm a `launching` shard now exits `1` with
  `batch_launch_unknown` and the recovery commands, where it used to report the
  whole grid as submitted; one the fleet shows as launched is recorded so.
