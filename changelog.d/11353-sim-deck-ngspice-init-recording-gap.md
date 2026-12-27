- **`klt sim` names the deck-list `options.ngspice_init` recording gap on a batch
  runner** (#11353; additive -- one new report-level diagnostic code, no
  `schema_version` change). A fleet runner `klt` from `0.10.0` up to, not
  including, `0.10.8` applies `options.ngspice_init` on a deck list but
  records no `environment.ngspice_init` (#9908 first shipped in `v0.10.8`), so
  the collected report read `worker_environment.ngspice_init: null` while
  `runner_compatibility` said `match` and the registry row said `supported` --
  a consumer requiring worker-observed init evidence learned of the gap only
  after collection. The gap is deliberately not a registry row (a row refuses
  under the default `runner_version_check: "enforce"`, and this runner runs the
  request correctly). Instead, when every image the batch image pointer
  publishes is known to sit in the gap, `klt sim` prints one
  `klt sim: warning:` before launch and submits as before; a deck-list
  `--dry-run` report and a `--submit-only` payload carry the finding as a
  top-level `diagnostics[]` entry with code `batch_deck_ngspice_init_unrecorded`
  and `source: "manifest"`. After collection, when the instance's own identity
  names such a runner and the worker's report carried no init block, the report
  carries the entry with `source: "runner"` and the runner version -- including
  when no manifest was readable. `--attach <job id>` judges the
  `options.ngspice_init` the job was submitted with, not the local file's. A
  block the worker did record always wins (a
  `0.10.6.devN` build that records is warned about before launch only); a
  merged split report carries one entry whose `jobs[]` names every affected
  slice. The entry carries `feature`, `runner_klt_version`, `client_klt_version`
  and `recording_min_runner_version`. Unchanged: a runner below `0.10.0` is
  still refused or reported `unsupported`; an unreadable runner version never
  refuses or signals; `worker_environment.ngspice_init` stays `null` (the
  client never fills it in from the request); corner requests and deck lists
  without init lines get nothing. The code is a valid
  `options.fail_on_diagnostic` code but a no-op, like its report-level
  siblings: it never sits on a corner. See `docs/cli/sim.md`, "Recording is a
  second, higher floor".
