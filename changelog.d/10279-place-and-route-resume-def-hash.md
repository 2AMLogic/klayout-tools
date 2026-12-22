- **`klt place-and-route --resume` re-runs the floorplan when its DEF is
  edited at the same path** (#10279). A `floorplan.method = "def"` stage
  key carried the request and the generated Tcl, which name only the DEF's
  pathname, and never its contents. Widening the die in the DEF and then
  resuming reused the stale floorplan checkpoint and every stage chained to
  it: the report kept the old die area (3,052,710 µm² for an input whose die
  now measured 3,111,410 µm²) and still said `ok`. The `floorplan` stage's
  input hash now includes the DEF's content hash, read from the path the
  Tcl's `read_def` uses (a request-relative `def_path` resolves against the
  request's directory, whichever directory `klt` runs from). An edit in
  place re-runs `floorplan` and each requested stage after it, with the die
  area a fresh run reports; an unchanged DEF is still reused. A
  `utilization` or `explicit` floorplan's keys are unchanged. Existing
  `def`-floorplan checkpoints re-run once after upgrading.
