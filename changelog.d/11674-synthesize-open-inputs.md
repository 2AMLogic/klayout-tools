- **`klt synthesize` reports an instance input port the RTL never connected,
  and a net cells read and nothing drives** (#11674). An omitted or empty
  port connection (`leaf u_leaf(.a(a), .y(y));` with `b` an input, or
  `.b()`) elaborates in Yosys as a constant `x` driver, so nothing in
  synthesis complained: the response said `status: ok` with a clean
  `structural`, `klt place-and-route` routed every other net and reported
  `unrouted_net_count: 0`, and the defect showed only as `x` in a
  four-state gate simulation. Both are now read from the written netlist
  as `structural.open_input_pins` and `structural.undriven_nets`, every
  finding named by module, instance, cell and port (or net) with its line
  in `structural.open_inputs`, and either sets `structural.has_critical`
  (exit `3`). Cells whose pin directions could not be read are listed in
  `structural.unchecked_cells`. `klt place-and-route` runs the same scan on
  the netlist it reads and refuses it before any stage, so a netlist that
  reached it without the finding (an older `klt`, a hand-edited netlist) is
  caught before the route. Unconnected outputs, `inout` pins and supply pins
  are never findings. To clear it, connect the port in the RTL or tie it on
  purpose there (`leaf u_leaf(.a(a), .b(1'b0), .y(y));`). See "Open inputs"
  in `docs/cli/synthesize.md` and "Netlist pre-flight" in
  `docs/cli/place-and-route.md`.
