- **`klt lvs` checks abstracted standard cells' substrate body pins from a
  flat bulk-net analysis** (issue #8325, additive — `schema_version`
  unchanged): after #8319/#8326 a substrate-layer LEF pin (sky130 `VNB`,
  gf180mcu `VPW`) named in `power_connectivity.expected_nets` still landed in
  `excluded_pins` and `unchecked_expected_pins`, because abstract-cell
  extraction binds it to the deck's synthesized substrate global, which
  reads the same whether the substrate is tied, untied or miswired. When the
  layout is a GDS `klt lvs` extracts itself, a second, flat extraction of the
  same file (no abstraction) now reads every NMOS device's bulk net and
  answers the pin at pin-name level: tied -> `match`; no substrate tap ->
  `mismatch` naming the pin and `vsubs`; taps on the wrong rail ->
  `mismatch` naming the pin and the net reached; one of two taps cut ->
  still `match`. The new `power_connectivity.substrate_pin_method`
  (`{"method": "flat-device-bulk", "pins": [...]}`, else `null`) names the
  method; `well_pin_method` is unchanged. The flat run happens only when a
  substrate-layer pin is named in `expected_nets` (3.4–4.2 s on a ~6,200-device
  GF180 block). A pre-extracted `layout.netlist`, a failed flat extraction
  and a layout with no NMOS stay indeterminate: the pin is kept in
  `excluded_pins` with a `reason` naming the cause.
