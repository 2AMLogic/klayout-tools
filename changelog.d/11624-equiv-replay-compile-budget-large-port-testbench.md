- **`klt equiv` no longer loses the counterexample replay on a large netlist: `request.replay_compile_timeout_s` sets the replay's compile budget, and the generated testbench compiles under Verilator at any port count** (#11624).
  The compile step of the counterexample confirmation had one fixed budget
  per replay backend (30 s for `iverilog`, 300 s for `verilator`) that no
  request field or `timeout_s` could raise, so on a netlist with many
  thousands of port bits an Icarus compile that ran past 30 s left
  `confirmed_by_simulation: null` and a `simulation_unavailable` diagnostic.
  The new optional `replay_compile_timeout_s` (a positive number of
  seconds; `null` or omitted keeps each backend's default) applies to
  whichever `sim_backend` compiles, is refused with exit `1` before any
  proof runs when malformed or above `2000000`, and a compile that still
  exceeds it is stopped together with the processes it started and reported
  naming the limit actually applied. Independently, both engines'
  testbenches put each `gold`/`gate` instance's whole connection list on
  one line, which Verilator's preprocessor rejects past 40 000 tokens
  (`Too many preprocessor tokens on a line`) — a few thousand one-bit
  ports were enough, so `sim_backend: "verilator"` and `"both"` could not
  compile the replay at all. The connection list is now wrapped at 100
  characters; a design of a few ports still gets the one-line form it
  always did. JSON field shapes and the default budgets are unchanged.
