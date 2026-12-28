- **A batch deck-list job killed before it publishes its report still says
  how it pinned its decks** (#11552, additive to the #10710 pool record — no
  `schema_version` bump). A job killed at its whole-job limit
  (`batch_job_timeout`), or one that failed, used to report
  `environment.remote.worker_environment.threads_per_worker: null` and
  `ngspice_init: null` even where every unit's `.spiceinit` carried the pin,
  because both were read from the deck report the kill took away — so a
  caller could not tell a pin applied from a pin dropped, on exactly the slow
  jobs where the question matters. The `local-parallel` runner a batch job
  re-invokes now writes its launch configuration into the `pool.json` it
  already wrote before its first unit (`launch`: `threads_per_worker`,
  `ngspice_init`), and a collected-but-unreported job reads both back from
  there: they equal what a published report from the same run would carry,
  for an explicit `options.threads_per_worker` and for the automatic
  multi-unit pin alike, when no unit finished too, on a blocking run,
  `--attach` and each shard of a split run. A collected report always takes
  precedence over the record. Both stay `null` for a runner image predating
  the block, when the outputs were not collected, or for a record that is
  malformed or names another run's decks — the client's request is never the
  fallback — and a lone worker with the option unset still reports
  `threads_per_worker: null`.
