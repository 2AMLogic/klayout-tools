- **`klt equiv` quotes the paths it writes into Yosys scripts** (#10258).
  A request directory, source, blackbox stub or liberty whose path contains a
  space, a tab, `;` or `#` now reads exactly like any other: every `read_*`
  and `write_*` line double-quotes such a path, which Yosys strips before
  opening the file, where before Yosys split it at the whitespace or ended
  the command at the `;`, so a path such as `c.lib; log X` also ran `log X`.
  Under a request directory that must be quoted, stage 1, stage 2 and the
  reset analysis name the `equiv_make` `-blacklist` / `-encfile` file by bare
  name and start Yosys in the run directory, because that pass opens its
  option files as written, quotes included. Before any engine runs, a path
  Yosys could not open literally is now exit `1` naming the field and the
  path: one carrying a double quote, a line break or a backslash, and one
  whose `*`, `?` or `[` pattern also matches another file, which Yosys
  would read instead. Ordinary paths produce byte-identical scripts.
  `klt synthesize` reads its sources through the same `read_verilog` writer,
  so a source path of that kind is quoted there too.
