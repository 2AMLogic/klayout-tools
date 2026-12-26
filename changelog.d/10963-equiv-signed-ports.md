- **`klt equiv` (`yosys-sequential` engine) no longer reports `equivalent` for designs that differ on a `signed` output port** (#10963).
  Yosys declares such a port `output signed [7:0] o;`, which the netlist
  port parser did not read. The port was then taken for an internal wire,
  and cut-point refinement could drop the very comparison that defines
  equivalence: two designs with different `signed` outputs could end
  `equivalent` (exit `0`), or stop with an error that no `$equiv` cells were
  left (exit `1`). A `signed` input was left undriven in the replay, so a
  `counterexample` could be "confirmed" on `z` bits alone. Re-run any
  `equivalent` result from this engine for a design with `signed` outputs.
  The parser now also raises an error when a port named in the module header
  has no declaration it can read, instead of leaving the port out.
