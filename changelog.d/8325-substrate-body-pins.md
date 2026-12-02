- **`klt lvs` checks abstracted standard cells' substrate body pins from a
  flat bulk-net analysis** (issue #8325, additive — `schema_version`
  unchanged): after #8319/#8326 a substrate-layer LEF pin (sky130 `VNB`,
  gf180mcu `VPW`) named in `power_connectivity.expected_nets` still landed in
  `excluded_pins` and `unchecked_expected_pins`, because abstract-cell
  extraction binds it to the deck's synthesized substrate global, which
  reads the same whether the substrate is tied, untied or miswired. When the
  layout is a GDS `klt lvs` extracts itself, a second, flat extraction of the
  same file (no abstraction) now reads the NMOS devices' bulk nets and
  answers the pin at pin-name level, graded only on the devices inside a
  placed instance of a cell whose LEF declares it (never the whole layout, so
  another master's or DNWELL island's bodies neither blame nor vouch for the
  pin): tied -> `match`; no substrate tap ->
  `mismatch` naming the pin and `vsubs`; taps on the wrong rail ->
  `mismatch` naming the pin and the net reached; one of two taps cut ->
  still `match`. The new `power_connectivity.substrate_pin_method`
  (`{"method": "flat-device-bulk", "pins": [...]}`, else `null`) names the
  method; `well_pin_method` is unchanged. The flat run happens only when a
  substrate-layer pin is named in `expected_nets` (3.4–4.2 s on a ~6,200-device
  GF180 block). A pre-extracted `layout.netlist`, a failed flat extraction,
  a layout with no NMOS and a pin with no NMOS inside its declaring cells stay
  indeterminate: the pin is kept in `excluded_pins` with a `reason` naming the
  cause, and a pin only an unplaced LEF macro declares stays in
  `unchecked_expected_pins`. A body on the deck's synthesized substrate
  identity (`vsubs`, `vsubs_iso<n>`) never matches a declared rail, even one
  named `VSUBS`; a block whose only checkable pins are body pins keeps the
  resolved `expected_nets` and its unobserved declarations.
