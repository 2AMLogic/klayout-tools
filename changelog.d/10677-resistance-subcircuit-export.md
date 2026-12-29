- **`klt extract --resistance-subcircuit PATH` exports the declared ports'
  resistor network as a standalone SPICE deck** (#10677, additive —
  `schema_version` unchanged). For every net with `--resistance-port` ports
  the deck holds one resistor-only `.SUBCKT <net>_RAIL` whose pins are those
  ports in declaration order and whose `R` cards are the Kron reduction of the
  port report's `pair_resistance_ohm`, so a testbench can `.include` it
  beside the schematic cell's netlist and instantiate the two in series. The
  report gains `resistance_subcircuit` (present only under the flag): the
  written cards per net, or `not_written` with a `reason` for a measurement
  that is not complete and solved. Port names that cannot be distinct SPICE
  pins (`0`, `gnd`, whitespace, two on one net differing only by case) are
  refused when the export is requested; the measurement report is unchanged.
