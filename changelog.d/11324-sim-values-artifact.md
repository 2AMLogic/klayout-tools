- **`klt sim` writes a runner-version-stable values artifact** (#11324). With
  `options.keep_artifacts`, every corner that has measurements writes
  `values.json` -- the measurement table as names and values in a versioned,
  canonical JSON serialization -- and lists it under `corners[].artifacts.values`
  (additive). It comes home from `batch` and `remote` like the log, and is never
  listed when the file is not there, nor by a `--resume` when another run has
  since overwritten it with other values. The bytes of `ngspice.log` / `xyce.log`
  depend on the runner's `klt` version (0.10.0 added the `klt_expr_begin` /
  `klt_expr_end` framing), so pin `values.json` by sha256 as long-term evidence
  and read the log as the diagnostic; see docs/cli/sim.md, "Values artifact".
  A sweep that keeps artifacts is now refused before dispatch when two corner
  IDs would share one artifact directory (e.g. process corners `rev.1` and
  `revp1`), where one corner's files used to overwrite the other's; rename one.
