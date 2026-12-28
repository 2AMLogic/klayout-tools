- **`klt sta` reports the N worst paths of a selection, each with its stage
  table, and every stage carries fanout, capacitance and slew** (#11198).
  A `constraints.report_paths` entry with `max_paths` (1 to 100) now returns
  up to N worst setup and N worst hold paths of its selection, worst first and
  one per endpoint, in a `worst_paths` block beside its `setup`/`hold`
  records; each row has its own `stages` table. `from_registers` /
  `to_registers` name every clocked register that is not a hard macro (an
  instance of a `request.macros` cell) at either end. Register ends resolve to
  their data pins even when a wildcard also matches their reset pins. A
  pin-only selection can still report `recovery` or `removal`. Every stage
  row, in the new tables and in `report_path_stages`, gains `fanout`,
  `cap_pf` (in pF for every Liberty capacitance unit) and `slew_ns`.
  A blank engine column is `null`.
  Requests without the new keys generate the same Tcl and response as before,
  with one exception under `report_path_stages`: the stage query now passes
  `-sort_by_slack`, so an endpoint that two capture clocks reach gets the
  worst path's table instead of an `unavailable` stage block.
