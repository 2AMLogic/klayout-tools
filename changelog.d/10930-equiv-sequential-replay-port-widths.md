- **`klt equiv` (`yosys-sequential` engine) no longer reports a genuine counterexample as `inconclusive` when its divergence sits above bit 0 of a multi-bit port** (#10930).
  The replay testbench declared every input and every `gold_`/`gate_`
  output one bit wide, whatever the port's width, so it drove only bit 0 of
  a multi-bit input and displayed only bit 0 of a multi-bit output. A real
  counterexample then did not reproduce, and the run exited 4
  (`inconclusive`) with a `counterexample_not_reproduced` warning instead
  of exiting 3 with `confirmed_by_simulation: true`. Each testbench net is
  now declared at the width the counterexample records for its port, or at
  the port's declared width in the flattened netlist when no cycle records
  one. No JSON field changes, and a 1-bit design's testbench is unchanged.
  For the file-size ratchet the netlist port parser moved from
  `equiv_seq_trace.py` to the new `equiv_seq_ports.py`
  (`klayout_tools.equiv_seq_ports`) and is re-imported by name, so the
  existing import paths keep working.
