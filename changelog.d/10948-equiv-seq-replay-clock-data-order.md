- **`klt equiv` (`yosys-sequential` engine) no longer reports a genuine counterexample as `inconclusive` when the inputs that produce its divergence change in the same step as a clock edge** (#10948).
  The counterexample replay drove every input of a step in one time step,
  so a clock edge sampled that step's data, or the preceding step's, by the
  simulator's ordering of the register's `always` block against the logic
  feeding it, where the solver's `clk2fflogic` model samples the preceding
  step's. A real counterexample then did not reproduce and the run exited 4
  (`inconclusive`) with a `counterexample_not_reproduced` warning instead
  of exiting 3 with `confirmed_by_simulation: true`; under
  `sim_backend: "both"`, Icarus and Verilator could load different steps'
  data into the same register and the run reported a
  `sim_backend_disagreement`. The replay now drives each step in two
  phases: the clock inputs first, so that an edge fires while the other
  inputs still hold the preceding step's values, then the remaining inputs
  (data and asynchronous set, reset or load). Each clock starts at the
  level its first replayed step holds, so that step is no edge.
  A clock is an input port that a flip-flop of the flattened netlist is
  sensitive to an edge of and that the same `always` block does not test;
  the parser is `equiv_seq_ports._parse_module_clock_ports`. Once the
  registers hold defined values, the replayed cycles are the solver's own.
  No JSON field changes. A design whose registers are clocked through an
  internal net (a gated clock) is still replayed in a single phase.
