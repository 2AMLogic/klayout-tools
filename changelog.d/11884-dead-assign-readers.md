- `klt synthesize` and `klt place-and-route` ignore undriven bits read only
  by unused Verilog assignments. A bit that reaches a cell input or module
  port through an alias still appears in `undriven_nets` (#11884).
