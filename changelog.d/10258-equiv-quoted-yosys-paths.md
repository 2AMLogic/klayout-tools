- **`klt equiv` quotes the paths it writes into Yosys scripts** (#10258).
  A request directory, source, blackbox stub or liberty whose path contains a
  space, a tab, `;` or `#` now reads exactly like any other: every `read_*`
  and `write_*` line double-quotes such a path, which Yosys strips before
  opening the file.
  Sequential proofs in quoted request directories elaborate from the
  invocation directory so that Verilog includes and memory images resolve
  as usual. Later passes can start next to an `equiv_make` option file and
  name it without quotes. Declared inputs can contain literal pattern
  characters and backslashes. The request directory must omit those
  characters. Proofs and report verification refuse script paths containing
  a double quote, line break or undecodable byte before starting Yosys.
