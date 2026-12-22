- `klt equiv` (`yosys-sequential` engine) no longer exits 1 with
  ``Failed to parse show expression `a_gold'`` when a design contains a
  `case` statement that Yosys lowers to `$pmux`. The arguments of the Verilog
  function Yosys writes for that cell (`a`, `b`, `s`) were read as ports of
  the top module; only the module's own ports are read now, and such a pair
  ends in a verdict (#10173).
