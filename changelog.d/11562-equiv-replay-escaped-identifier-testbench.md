- **`klt equiv` replays a counterexample whose top-level port is a Verilog
  escaped identifier or a reserved word** (#11562). The combinational
  engine's confirmation testbench emitted every port name verbatim, so a
  port the flattened netlist declares as `input \a.b ;` or `input \reg ;`
  produced `wire a.b = 1'b1;` / `reg reg;`: the testbench did not compile,
  the replay was skipped with a `simulation_unavailable` diagnostic and
  `counterexample.confirmed_by_simulation` stayed `null`. The
  `yosys-sequential` engine already escaped such a name but not a reserved
  word, so `\reg ` failed there too. Both testbenches now spell such a port
  as a whitespace-terminated escaped identifier (the IEEE 1800 reserved
  words), so the replay runs and confirms. The `iverilog` replay compile now
  also passes `-gno-xtypes`, because Icarus reserves `bool` and `wreal` by
  default while Yosys writes such a port unescaped into the netlist. The
  JSON report keeps the plain, unescaped spelling in
  `diverging_outputs` and `simulation.gold_outputs`/`gate_outputs`, and a
  design whose ports are plain identifiers gets a byte-for-byte unchanged
  testbench.
