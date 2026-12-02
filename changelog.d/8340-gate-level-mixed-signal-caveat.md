- **`klt sim` warns when a gate-level XSPICE deck shares the solver with
  analog elements** (issue #8340, 2026-11-30, additive — `klt sim`
  `schema_version` unchanged): an ngspice run declaring
  `netlist_source: "gate-level"` whose deck has a `d_genlut`/`d_dff`
  model in scope beside an analog element gets one non-fatal top-level
  `diagnostics[]` entry, `code: "gate_level_mixed_signal_caveat"`. It cites
  a single reporter's unreproduced observation of a lost transition (cause
  unconfirmed). Grades, `status` and exit codes are unchanged, and the
  ngspice pin is untouched. `SUPPORTED_NETLIST_SOURCES` moved to
  `klayout_tools.sim_netlist_source` and is still importable from
  `klayout_tools.sim`.
