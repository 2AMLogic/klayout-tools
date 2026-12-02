- refactor(lvs): split the gate-level Verilog parser out of `verilog_netlist.py`
  into three acyclic `shared-core` leaves -- `_verilog_netlist_expr.py`
  (expressions, constants, ranges, `VerilogNetlistError` and the new
  `ParsedVerilogModule`/`ParsedVerilogInstance` `TypedDict`s),
  `_verilog_netlist_assign.py` (`assign`/concatenation/alias resolution) and
  `_verilog_netlist_parse.py` (module/header/instance parsing and the public
  `parse_gate_level_verilog`/`collect_gate_level_port_aliases`) -- leaving
  `verilog_netlist.py` the SPICE `.SUBCKT` half plus re-exports, under the
  500-line limit. `parse_gate_level_verilog` now returns
  `list[ParsedVerilogModule]`, retiring the file-size, complexity and type
  baseline entries the untyped return carried and the `cast`/`# type: ignore`
  workarounds in `verilog_pin_bind.py`, `verilog_module_names.py` and the
  consumers. No behaviour change: parsed output and SPICE are byte-identical,
  the strict parser still rejects unsupported part-select assigns while the
  SDF inventory still recovers every instance (#7831), and `klayout_tools.verilog_netlist`
  continues to export its public API and the private helpers used by repository
  callers (#8577).
