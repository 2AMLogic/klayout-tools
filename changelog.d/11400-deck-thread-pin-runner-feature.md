- **A `klt sim` deck list that sets `options.threads_per_worker` is, by
  default, refused before launch on a fleet image older than `klt` 0.10.8
  instead of running every deck unpinned** (issue #11400, behavior fix — `klt
  sim` `schema_version` unchanged;
  `environment.remote.runner_request_features.required` gains one additive
  name, `decks[] options.threads_per_worker`). `decks[]` only honours the
  explicit pin from 0.10.8 (#9908, `0f4a9e37b`), but the runner feature gate
  judged it by no row at all, so a `0.10.0` fleet worker -- same major.minor
  as a `0.10.13` client, hence `runner_compatibility: "match"` and
  `runner_request_features.status: "supported"` -- took the job and ran each
  deck on ngspice's default OpenMP team, with a null
  `worker_environment.threads_per_worker` the only trace. A new
  deck-list-scoped registry
  row (`0.10.8`; a use only when `decks[]` is non-empty **and** the option is
  set) now feeds the existing checks: under the default
  `runner_version_check: "enforce"` the submit and `--dry-run` are refused with
  `batch_runner_feature_unsupported` naming the pin when the published batch
  image predates it, and with the image identity unknown the job's own
  preflight exits 87 with the same code before `klt sim` runs. Under `warn`
  the submit proceeds with one stderr warning naming the pin and the runner
  version when known; a runner identified only by the collected identity file
  is reported `runner_request_features.status: "unsupported"` with the row in
  `missing` and a top-level
  `batch_runner_request_feature_predated` diagnostic, which a merged split
  report keeps. `runner_compatibility` keeps its major.minor meaning and
  missing worker launch evidence stays `null`. Unchanged: a 0.10.8 runner is
  `supported` with no pin warning; a deck list with the option unset has no
  pin requirement (the implicit pool pin needs no runner feature); a corner
  request acquires no deck-specific requirement. The row is not mandatory, so
  `warn` still submits. To reach an older runner, put `set num_threads=<N>` in
  `options.ngspice_init` (floor 0.10.0) or in a `.spiceinit` input of each
  deck.
