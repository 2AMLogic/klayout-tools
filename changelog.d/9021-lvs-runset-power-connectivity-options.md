- **`klt lvs` with `engine: "klayout-runset"` accepts `options.power_connectivity`** (#9021).
  The engine graded `power_connectivity` on its own extracted netlist but refused every
  value of the option, so a multi-supply-domain design compared against a SPICE reference
  got a `power.inconsistent_pin_net` finding whose named remedies (`expected_nets`, `false`)
  the engine rejected with an application error. The runset engine now takes the same
  `false`, `true` and `{"expected_nets": {...}}` shapes as the `klayout` engine, through the
  same parser and with the same error messages; `domains` (#8996) is not graded by the runset
  engine yet (#9022) and is refused with an application error rather than accepted and
  ignored. `false` reports `unchecked` with reason
  `disabled by options.power_connectivity: false` and no `power.*` finding; `expected_nets`
  upgrades each named pin to the absolute `power.unexpected_pin_net` check, is echoed
  resolved (upper-cased, key-sorted) in `expected_nets`, and names pins nothing was observed
  on in `unchecked_expected_pins`. `true` and an omitted option behave as before. The value
  is echoed verbatim in `options` (absent when omitted) and replays through `--check
  --rerun`. No JSON shape change: the block never alters the report's `status`, and the
  power block moved unchanged in behaviour to `klayout_tools.lvs_runset_power`, with
  `lvs_runset.runset_power_connectivity` still importable.
