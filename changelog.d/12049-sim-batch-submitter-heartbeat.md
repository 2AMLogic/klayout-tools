- **A sharded `klt sim --backend batch` run says whether its submitter is still
  alive** (#12049, additive). A shard map copied to another host could be resumed
  while the run that wrote it was still going, launching its shards a second
  time. Each invocation that can launch jobs now keeps a heartbeat record in the
  job bucket, under an `owner_record` value the map carries, refreshed every
  30 s. `--resume` and `--attach` report it as `environment.remote.submitter`.
  While another invocation is live, `--resume` and a `--submit-only` retry refuse
  with `batch_submitter_live`, and `--attach` collects but leaves unlaunched
  shards to it. A run that ended stops blocking at once, a silent one after
  300 s, and `KLT_BATCH_TAKE_OVER=<invocation_id>` overrides a named one. A map
  with no record, or a record that cannot be read, is `unknown` and proceeds as
  before. See [docs/cli/sim.md](docs/cli/sim.md#submitter-heartbeat) for what the
  guard does not cover.
