- **`klt equiv` quotes the paths it writes into Yosys scripts** (#10258).
  A request directory, source, blackbox stub or liberty whose path contains a
  space, a tab, `;` or `#` now reads exactly like any other: every `read_*`
  and `write_*` line double-quotes such a path, which Yosys strips before
  opening the file, where before Yosys split it at the whitespace or ended
  the command at the `;`, so a path such as `c.lib; log X` also ran `log X`.
  Sequential proofs in quoted request directories elaborate from the
  invocation directory so that Verilog includes and memory images resolve
  as usual. Later passes can start next to an `equiv_make` option file and
  name it without quotes. Proofs and report verification refuse paths
  containing a double quote, line break, backslash, undecodable byte, or
  the pattern characters `*`, `?` and `[` before starting Yosys. The error
  names the field and path. Ordinary paths produce byte-identical scripts.
  `klt synthesize` reads its sources through the same `read_verilog` writer,
  so a source path of that kind is quoted there too.
