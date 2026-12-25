- **`klt lvs` compares a mixed-signal top against SPICE plus gate-level
  Verilog** (#11156). `reference.gate_level_verilog` names the Verilog of the
  module(s) `reference.netlist` instantiates, so the digital part needs no
  hand-written SPICE, pin-only stubs or per-tap cards. Power connectivity is
  graded, and power-only cells pruned, for the digital library cells only.
  `--check --rerun` and `--backend batch` carry the Verilog files.
