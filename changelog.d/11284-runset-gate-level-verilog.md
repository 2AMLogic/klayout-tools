- **`klt lvs` `"engine": "klayout-runset"` accepts `reference.form:
  "gate-level-verilog"`** (#11284). The Verilog is converted exactly as the
  `"klayout"` engine converts it (each library cell a signal-only pin stub,
  its pin order resolved through `reference.library` with
  `reference.pdk`/`reference.pdk_root`, or `reference.pin_order_files`) and
  staged for the runset, so a process with no curated extraction deck can
  compare a routed digital block through its own runset and still get an
  instance-level `power_connectivity` verdict: a matching design reports
  `status: "match"` and `power_connectivity.status: "match"`, a changed
  signal connection is a comparison `mismatch`, and an instance's supply pin
  on the wrong rail with `options.power_connectivity.expected_nets` is a
  `power.unexpected_pin_net` finding naming the pin, instance and cell while
  the compare stays `match`; a runset that leaves the pins unnamed reports
  `unchecked` with a reason. The runset must keep the named cells as
  subcircuits with supply pins (docs/cli/lvs.md, "klayout-runset"). Neither
  side carries a device, so `coverage.checked` lists the paired cell types
  (again under `coverage.compared_cell_types`), the layout-only supply nets
  and pins the comparer tolerates are `warning` entries, and the report
  records the pin-order sources (`reference_conversion`,
  `provenance.pin_order_sources`, `provenance.pdk`) for `--check` and
  `--check --rerun`. `hints.short_nets.nets` and the SPICE-only
  `reference.*` keys are refused with this form. Additive: no
  `schema_version` bump.
