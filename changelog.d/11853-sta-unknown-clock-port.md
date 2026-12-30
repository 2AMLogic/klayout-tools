- **`klt sta` rejects a clock port that is not in the design** (#11853). A
  `constraints.clock_port` or `constraints.clocks[].port` that names no port,
  a wildcard, a whole bus or an output port is now a request error naming the
  field and value. Such a run used to exit 0 with `status: ok` (a wildcard was
  expanded; a typo left every register unclocked). So is a name that two
  distinct ports report, one the engine resolves to a different port (such
  as `clk[00]` resolving to `clk[0]`), or one containing whitespace, control
  characters, a leading dash, a bracketed range such as `clk[1:0]`, or any of
  `\ { } " * ?`.
