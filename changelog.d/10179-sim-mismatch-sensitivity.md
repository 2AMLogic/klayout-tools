- **`klt sim` reports deterministic per-instance mismatch slopes** (#10179).
  A new `mismatch_sensitivity` request block names one scalar `tran`
  measurement and `{instance, parameter}` probes (`delvto`, `mulu0`) on
  top-level instances of the netlist or of a flat include. For each PVT point
  it runs the nominal circuit and one `±step` pair per probe with global and
  local random variation off, and the report gains a top-level
  `mismatch_sensitivity` object: the signed central-difference slope per
  probe, the one-device sigma read from the selected model's own wrapper at
  the instance's geometry, each contribution, and their quadrature sum per
  point. A coefficient the model sets to zero contributes a numeric `0`; an
  unavailable coefficient or a failed reading is named and leaves that
  point's budget `complete: false` with no total. The caller's circuit,
  include and PDK files are used as they are. gf180mcu on ngspice, local
  backends (`local`, `local-parallel`); worked example in
  `examples/sim/request-mismatch-sensitivity.json`.
