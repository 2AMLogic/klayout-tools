- **A `klt sim` deck list that sets `options.ngspice_init` is, by default,
  refused before launch on a fleet image older than `klt` 0.10.0 instead of
  running with the lines dropped** (issue #9024, behavior fix — `klt sim`
  `schema_version` unchanged; `environment.remote.runner_request_features.required`
  gains one additive name, `decks[] options.ngspice_init`): `decks[]` only
  honours the option from 0.10.0 (#5738), but the runner feature gate judged
  it by the corner request's `0.7.0` floor, so a deck list carrying it passed
  the pre-submit check against a `0.9.x` image, `--dry-run` reported
  `status: "valid"`, the job ran, and every init line was silently ignored —
  every unit still reported `pass` with empty `diagnostics`, so nothing
  distinguished the run from one that had applied the lines. A new
  deck-list-scoped registry row (`0.10.0`; a use only when `decks[]` is
  non-empty **and** the option is set) now feeds the existing checks: under
  the default `runner_version_check: "enforce"` the submit and `--dry-run`
  are refused with `batch_runner_feature_unsupported` when the published
  batch image predates it, and a runner learned only after the run is
  reported `runner_request_features.status: "unsupported"` with the row in
  `missing`. A deck list without the option and a corner request with it are
  unchanged (`0.7.0` still governs the corner path).
  `runner_version_check: "warn"` still submits. The floor compares release
  segments, so a post-`v0.9.2` development build (`0.9.3.devN`) is refused as
  well, even one that includes #5738 — the same fail-safe trade-off as
  `corners.params`. To reach an older runner, stage the lines as a
  `.spiceinit` input of each deck instead of setting the option.
