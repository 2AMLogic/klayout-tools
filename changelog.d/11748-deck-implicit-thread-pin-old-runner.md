- **A `klt sim` batch deck list no longer runs unpinned, unannounced, on a
  fleet image older than `klt` 0.10.8** (issue #11748, behavior fix; `klt sim`
  `schema_version` unchanged). With neither `options.threads_per_worker` nor a
  `num_threads` line in `options.ngspice_init`, such a runner started every
  unit on ngspice's default thread team, and units sharing the host timed out
  while the report read `runner_request_features.status: "supported"`. For a
  job of two or more decks (and `options.max_workers` other than 1), the job
  command now reads the runner's version on the instance and, on an older one,
  puts `set num_threads=1` ahead of `options.ngspice_init`; the report records
  it as `environment.remote.deck_thread_pin`. Where the pin cannot be forwarded
  (units staging their own `.spiceinit` without `num_threads`, or a runner
  before 0.10.0), `runner_version_check: "enforce"` refuses and `warn` reports
  `decks[] implicit thread pin` as missing. A development build numbered below
  0.10.8 may already have the pin, so the job asks its own `klt` before adding
  or refusing anything.
