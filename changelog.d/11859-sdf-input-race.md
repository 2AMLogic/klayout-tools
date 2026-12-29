- **SDF-annotated runs report a bench that races the clock tree** (#11859).
  `klt functional-verification` adds `environment.sdf.input_race` when a data
  input changes after a clock-port edge but before the annotated clock reaches
  a flip-flop, which then samples it one cycle early (cocotb's `await
  RisingEdge(clk)`, then drive, on a routed netlist). Drive such inputs on the
  inactive edge. The verdict is unchanged.
- **`options.sdf.timing_checks: true` no longer alters annotated net delays**
  (#11859). Its monitor root made Icarus simulate `INTERCONNECT` delays below
  half an SDF time unit as zero, and larger ones as multiples of 100 s. Re-run
  verdicts recorded with the option on.
