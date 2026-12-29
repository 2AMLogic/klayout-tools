- **`klt sta` resolves wildcard path selectors in seconds instead of tens of
  seconds per corner** (#11865). The shared resolver behind
  `constraints.report_paths`, `constraints.multicycle_paths`,
  `constraints.path_delays` and `constraints.false_paths` runs one bounded,
  read-only `find_timing_paths` query before its resolution loop. On the
  pinned OpenROAD (26Q3-1510) a pin's `clocks` property is a clock-network
  search until some timing has run -- about 0.3 ms a pin, 40 s for the two
  `*` ends of `{"from": "*", "to": "*", "max_paths": 5}` on a
  24,002-instance, 4,000-register sky130 netlist -- and a lookup afterwards
  (the same pass: 4 s). The query prints nothing, changes no constraint and
  sits with the resolution, ahead of `read_spef` and the exception blocks;
  the selected registers and pins, the request errors (`unclocked_register`,
  `matched_nothing`) and every later number are unchanged, and a request
  without any of the four fields emits the same Tcl as before.
