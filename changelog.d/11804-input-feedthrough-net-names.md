- **`klt place-and-route` completes hierarchical designs with input
  feedthroughs** (#11804). A netlist that passed an input port through a
  submodule to a differently named wire routed, then exited 1 at
  `verilog_port_bindings`, because OpenROAD's `write_verilog` drops an input
  port's binding to a net with another name. The `floorplan` stage now names
  each input and `inout` port's net after the port, so DEF, `verilog_path`,
  SPEF and reports use the port name for that net. Instance names are
  unchanged. Because the floorplan script changed, `--resume` re-runs stages
  checkpointed by an earlier version.
