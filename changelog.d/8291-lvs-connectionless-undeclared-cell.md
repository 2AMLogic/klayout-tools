- **LVS accepts a connectionless instance of an undeclared cell in gate-level Verilog references** (#8291, 2026-11-30).
  `test_cell test_instance();` -- a module with no ports, instantiated with no
  connections, that no pin-order source declares -- no longer aborts
  `reference.form: "gate-level-verilog"` with `no resolvable pin order`: an
  instance that names no pin needs none, so it is written as a pinless
  `.SUBCKT test_cell` / `.ENDS test_cell` stub and a call with no nets,
  keeping the instance in the compare (a layout without it still mismatches).
  The decision is per cell type across every instance; an unknown cell with
  any named pin, `.A()` and `.A(net)` alike, still errors. A `.subckt <name>`
  header with no pins now parses as an explicit zero-pin order instead of
  being skipped.
