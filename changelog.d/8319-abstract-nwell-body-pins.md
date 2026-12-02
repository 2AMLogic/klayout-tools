- **`klt lvs` checks abstracted standard cells' n-well body pins**
  (issue #8319, 2026-11-30, additive — `klt lvs` `schema_version`
  unchanged): with `layout.abstract_cell_lef`, `power_connectivity` used to
  set every well/substrate-layer LEF pin aside (`excluded_pins`, #4363), so
  an `expected_nets` naming sky130 `VPB` or gf180mcu `VNW` landed in
  `unchecked_expected_pins`. `klt extract --abstract-cells
  --abstract-cell-lef` now probes an n-well-layer `PORT` box on the
  restored well conductor only (never the metal fallback that picked up
  whatever crossed the box centre), and marks the netlist header; `klt lvs`
  then checks those pins like metal power pins — a cut well tie or a well
  tied to another net is a `mismatch` naming the pin and net — and reports
  the new `power_connectivity.well_pin_method`
  (`{"method": "abstract-well-conductor", "pins": [...]}`, else `null`). A
  pre-extracted netlist without the header comment keeps the #4363
  disclosure, with a re-extract `reason`. Substrate-layer pins (`VNB`,
  `VPW`) stay excluded: they bind to the synthesized substrate global.
  The header comment is per master and pin
  (`* klt: … bound to the restored well conductor: <MASTER> <PIN>`) and is
  written only for pins that landed on the `nwell` conductor through a LEF
  n-well box or a `well_label` text — a pin resolved from a metal label
  (cross-layer fallback) is never marked, nor is another master next to a
  marked one. `abstracted_cells[]` gains `nwell_body_pins` when non-empty.
