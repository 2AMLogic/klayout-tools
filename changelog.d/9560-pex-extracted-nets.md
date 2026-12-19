- **`klt pex` compares a DUT-internal net under its extracted name with `extracted_nets`** (#9560,
  2026-12-09). A testbench measurement could name a DUT-internal node only as the schematic
  spells it, so on the extracted leg -- where extraction names a net by its labels, joined
  with `|`, or `$N` when none does -- the probe had no value. `sides: "schematic"` kept the
  observation and dropped the comparison, and the only other route promoted the net to a DUT
  pin. A measurement may now declare `"extracted_nets": {"<schematic net>": "<extracted net
  name>"}`: on the extracted and device-only legs each `<DUT instance>.<schematic net>` token
  of its `spice` card or `expr` is rewritten to the mapped name, the schematic leg is
  unchanged, and each of its delta rows carries an additive `extracted_nets` object naming
  the map and both texts. A mapped name that is not a net of the extracted netlist gives the
  row `status: "error"` with `error.code: "extracted_net_missing"` and a message naming the
  net; the measurement is left off that leg, so the row comes from klt's own check and not
  from the engine's report of an unknown node. An anonymous `$N` target, `extracted_nets`
  beside `sides` or on an `intermediate` expression, a measurement with neither `spice` nor
  `expr`, and a key the text does not reference are refused before extraction. Omitting
  `extracted_nets` leaves every report byte-identical.
