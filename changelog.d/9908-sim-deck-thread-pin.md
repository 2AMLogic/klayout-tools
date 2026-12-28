- **`klt sim` deck lists pin ngspice's thread count as corner requests do,
  and their reports record the launch configuration** (#9908, behavior fix
  plus additive fields — no `schema_version` bump). A deck unit ran on
  ngspice's default OpenMP team unless the caller supplied
  `set num_threads=1` through `options.ngspice_init`, so a deck pool on the
  batch fleet ran one team per worker and oversubscribed the instance
  (measured on the fleet: four decks killed at a 300 s per-unit budget
  unpinned, 64–147 s each pinned, on the same runner and instance type).
  `options.threads_per_worker` is now validated on a deck-list request with
  the corner error, forwarded in the worker request, and applied to every
  unit — a one-deck request included. With it unset, the executing host
  writes `set num_threads=1` as the first line of each pending unit's
  generated `.spiceinit` when the pool it resolved, host and memory caps
  included, can run more than one of the job's or shard's pending decks at
  once; a lone worker keeps the ambient behaviour. The pin precedes
  `options.ngspice_init` lines, and a `.spiceinit` a unit stages itself keeps
  its bytes after the pin, so either can override it. The worker's report
  carries `environment.threads_per_worker` and
  `environment.ngspice_init`; a single-job `batch` report exposes them
  through `environment.remote.worker_environment`, a split report keeps each
  shard's own beside its `unit_ids` (`--attach` included), and missing
  evidence stays `null`.
