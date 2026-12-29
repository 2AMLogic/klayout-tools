- `klt synthesize` and `klt place-and-route` ignore undriven bits read only
  by unused Verilog assignments. A bit that reaches a cell input or module
  port through an alias still appears in `undriven_nets`, including through a
  named or delayed gate or switch primitive (#11884).
