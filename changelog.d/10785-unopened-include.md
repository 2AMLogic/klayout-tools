- **`klt netlist` warns when xschem could not open a symbol's include** (#10785).
  A symbol's `spice_sym_def` may `.include` a file whose `.subckt` line gives
  the pin order. When xschem cannot open it, for example after
  `tcleval(.include [pwd]/amp2.txt)` from a directory that does not hold the
  file, it keeps the symbol's own pin order and says so once on stdout. The
  export still reported `status: generated` with no `warnings`, so an instance
  line could be wired to the wrong ports with nothing but `diagnostics.stdout`
  to show for it. `klt netlist` now reads xschem's whole stdout for that report
  and adds a `warnings` entry, `include_not_opened`, naming the file as xschem
  printed it, also when the name spans lines; a `klt netlist: warning:` line
  goes to stderr. `status`, the exit code and the netlist bytes are unchanged,
  so a deck whose include exists only where the simulation runs is still
  exported. The entry is added with `-o`, with `--output-dir` and with
  `--check`, and when the deck that carries the include is a split sibling
  `-o` omits. A failing gate, such as `unresolved_symbol`, still fails the
  run. Under `--backend batch` the client's payload carries no `warnings`, so
  the entry does not reach the caller. See `docs/cli/netlist.md`, "An include
  xschem could not open is a warning, not a failure".
