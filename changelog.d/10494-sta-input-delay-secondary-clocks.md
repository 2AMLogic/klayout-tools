- **`klt sta` no longer applies the scalar `input_delay_ns` to secondary clock
  ports** (#10494). This changes the timing constraints of requests that
  declare several `constraints.clocks` and set the scalar: only the primary
  clock's port was left out of the default `set_input_delay`, and now every
  declared clock port is, with or without `input_delays`/`output_delays` maps,
  as `klt place-and-route` already did. The old delay launched primary-clock
  arrivals into the other clock's tree. On a two-flop, two-clock sky130 design
  (OpenROAD `26Q3-1510-g6cb3f2b704`) with `input_delay_ns: 0.0`, that reported
  the primary clock's `clock_propagation.max_network_latency_ns` as 0.221649
  instead of 0.102638, listed the other clock's flop in `clock_sinks_sample`,
  and reported `estimated_power_mw` as 0.0402 instead of 0.0191; all three now
  equal the run without an input delay, and slack did not change on that
  design. To keep a delay on a secondary clock port, name the port in
  `input_delays`: such an entry is still emitted as written. A request with
  one port clock generates the same Tcl as before.
