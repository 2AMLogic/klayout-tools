- **`klt sim` refuses a malformed `measurements[].limits` before any corner
  starts** (#10228). A bound written as a string (`"2"`, or a SPICE suffix such
  as `"3u"`) reached the grading comparison unvalidated and crashed the sweep
  with a `TypeError` traceback after the grid had been simulated, and a boolean
  bound was compared as `0`/`1` and graded; both passed `--dry-run` as
  `status: "valid"`. A `limits` that is not an object, and a `min`/`max` that is
  not a number or a supply-relative object, now raise `SimError` (exit 1)
  naming the measurement, the field and the value -- under `--dry-run` too, and
  on `analysis_steps[].measurements[]` as well. A numeric or supply-relative
  bound is unchanged. Docs: `docs/cli/sim.md`'s "Measurement limits" section.
