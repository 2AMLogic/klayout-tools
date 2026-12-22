- **`klt netlist` fails when xschem reports a symbol it could not load** (#10507).
  A missing symbol on an instance with its own `format` used to produce a
  device card with no terminal nodes and `status: generated`. The run now
  exits 1 with `unresolved_symbol` on xschem's `l_s_d(): Symbol not found:`
  stderr report, before anything is written or compared with `--check`.
  The report counts when xschem prints it without a symbol name, as it does
  for a reference such as `@lib/nfet.sym`.
  A missing pin symbol inside a schematic used as a symbol also fails the
  export, preventing a device card with a lost terminal. A missing instance
  used only for drawing inside a symbol triggers the same error.
  This also fails a schematic whose only user of the missing symbol has
  `spice_ignore` set, which generated before: make the symbol resolvable or
  remove the instance.
