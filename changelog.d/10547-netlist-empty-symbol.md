- **`klt netlist` detects empty symbols and missing child schematics** (#10547).
  The local backend reports `empty_symbol` when a top-sheet instance loads
  without symbol content, including a generator that returns nothing. It
  reports `missing_schematic` when the export calls an empty subcircuit
  produced for a schematic xschem could not open. Working pinless symbols,
  embedded symbols and valid schematic redirects continue to netlist.
  Both errors stop generation, comparison and split-file publication before
  any destination is written.
