- **`klt sim`: `measurements[].on_absent: "inconclusive"` keeps a corner from
  reading `pass` when an optional measurement that carries `limits` is absent**
  (#11903). By default (#2925) an `optional` measurement with no value is
  `status: "absent"` and its `limits` are never evaluated, yet the corner
  grades from its other measurements -- `pass` when they pass, with only a
  `coverage.skipped[]` entry disclosing the unevaluated bound. The new field
  opts in per measurement: when that measurement is absent, its corner grades
  `status: "inconclusive"` (not counted in `passed`, report `inconclusive`,
  exit 4) with a `warning` marker diagnostic `measurement_unevaluated` naming
  it, and the measurement's rollup `status` is `inconclusive` rather than
  `pass`. The entry itself stays `absent` (still not a simulator failure; a
  rejected `.meas` card still grades `error`), every other measurement on the
  corner keeps its status and rollup (unlike `options.fail_on_diagnostic`,
  which distrusts the whole corner), and a request that declares neither
  field reports byte-identically. The field is validated with `optional`
  (`"absent"`/`"inconclusive"`, and it requires `optional: true`; otherwise
  exit 1) and is scalar-analysis only. `klt sim-reassess` recomputes the
  marker from the request and agrees with a live run. Saved rollups carry
  the policy through shard merges. Valid sibling values still feed Monte
  Carlo statistics and cross-corner reductions. Remote and batch collection
  refuse worker results that ignored an opted-in absence. See
  `docs/cli/sim.md`'s "Optional measurements" and `docs/json-contract.md`.
