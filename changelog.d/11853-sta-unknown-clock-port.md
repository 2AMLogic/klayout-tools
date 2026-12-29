- **`klt sta` rejects a clock port that is not in the design** (#11853). A
  `constraints.clock_port` or `constraints.clocks[].port` that names no port,
  a wildcard, a whole bus or an output port is now a request error naming the
  field and value. Such a run used to exit 0 with `status: ok` (a wildcard was
  expanded; a typo left every register unclocked).
