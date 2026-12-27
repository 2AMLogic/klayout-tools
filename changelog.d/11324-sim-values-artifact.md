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
