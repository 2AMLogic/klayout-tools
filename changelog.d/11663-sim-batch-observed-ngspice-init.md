- **A collected corner-mode `klt sim --backend batch` report surfaces the
  init file its workers actually read, and warns when a worker read none**
  (#11663). Since #5648/#6045 the client's `environment.ngspice_init` says
  `source: "runner"` while the worker's own observation sits a level down on
  `environment.remote.worker_environment.ngspice_init` (and each `fleet[]`
  member), so a batch replay of decks minted under a client-side init file
  gave no sign that the same lines were not declared. The `runner` block now
  carries `observed`: the worker's `{source, lines, sha256}` when every job
  of the run reported the same one, `null` when the jobs differ or any is
  unobserved -- never one member's value for the whole run, and never a
  client value in place of a missing one. Corners reused by `--resume` count
  too: the checkpoint and completion record keep each corner's observation
  (an older record without one leaves `observed` `null`). A run where any job's worker
  reported `source: "none"` on a request that declares no
  `options.ngspice_init` also emits one `klt: warning:` on stderr, naming the
  option and no path; unit statuses, the exit code and stdout JSON are
  unchanged, and nothing warns when lines are declared, the observation is
  unknown, the engine is xyce or the backend is not `batch`. `source`,
  `lines` and `sha256` keep their values; additive, no `schema_version` bump.
