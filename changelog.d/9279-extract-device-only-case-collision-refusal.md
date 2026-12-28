- **`klt extract` no longer writes a device-only netlist in which two distinct nets of one circuit differ only by case** (#9279, 2026-12-07).
  ngspice folds case, so nets `Y` and `y` written into one `.SUBCKT` were one node: the
  port declared twice, two nets the layout keeps apart silently shorted, and only a
  `warnings[]` entry to show for it. A device-only run that writes a persistent netlist
  (the default, or `-o`) now exits 1 before the output is opened, naming both spellings
  and pointing at relabelling a net or `--no-netlist`; a fresh destination is left absent
  and an existing one, including the default `<input>.spice`, is untouched. The check
  compares the spelling each net will have in the finished deck, read from the writer
  itself: its `$<n>` suffix (`Y$1` beside a drawn `y$1` collides), its `\xHH` escapes
  (`a|b` is written `a\x7cb`, not the `A|B` of a merged label; `ß` is not `SS`), the
  ports `--tie-declared-pins` adds and any `--safe-spice-names` rename. An internal
  net the writer already respells (`vpwr` -> `vpwr$1` beside a `VPWR` port) and a spelling
  `--hierarchical-cells` places in separate circuits still write. `--no-netlist` still
  returns the report with both `nets[]` entries and the warning. The `--parasitics`
  refusal (#7091) is unchanged.
