- **A failing `repair_antennas` pass names its step and candidate nets, and
  keeps its congestion report** (#10015). The `"route"` stage handed
  `global_route -congestion_report_file` a literal path; the pinned OpenROAD
  (`26Q3-1510-g6cb3f2b704`) stores that argument's `const char*` without
  copying it and reads it back whenever `repair_antennas`'s incremental
  re-route saves congestion, after the Tcl word is gone. One request could
  then end in `[ERROR ODB-0269] Unable to open <bytes> to write markers`, or
  in `[ERROR GRT-0232] Routing congestion too high.` with the report never
  written -- neither naming the step or a net. The path now arrives through
  a Tcl variable that lives for the whole script (same destination and
  flags), and each repair pass opens with a marked `check_antennas -verbose`
  block, the only engine output that names antenna-violating nets. When the
  engine's `Error: <script>, <line> <code>` trailer lands on a
  `repair_antennas` call or on the `detailed_route` reroute that closes a
  pass, the route-stage error keeps its original diagnostic and exit status
  and additionally appends an `-- antenna repair pass <i> of <n> failed in
  ...` clause and an `error.antenna_repair` object (`failed_step`,
  `pass_index`, `pass_count`, `diode_cell`, `script_line`, `command`,
  `candidate_nets`, `candidate_violation_count`). The nets are labelled
  candidates: the engine reports the set entering the pass, not which one
  failed. Any other route-stage failure is unchanged. Measured live on the
  reported sky130A macro case, 24 default-repair runs per build: before, 23
  `GRT-0232` and 1 `ODB-0269`, no congestion report on any; after, 24
  `GRT-0232`, a report and the repair context on every one. `GRT-0232` is
  the engine's own incremental-routing verdict and still fails the run.
  `max_antenna_repair_iterations: 0` behaves as before. Additive: no
  `schema_version` bump.
