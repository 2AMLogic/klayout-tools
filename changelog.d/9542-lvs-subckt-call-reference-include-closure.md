- **`klt lvs` converts a `subckt-call` reference's whole `.include` closure** (#9542).
  `reference.form: "subckt-call"` converted only the text of the file `reference.netlist`
  named, while KLayout's reader reads every file its `.include`/`.inc` lines reach. A
  device `X` card in an included file — a top netlist plus the block netlists beside it,
  what a hierarchical xschem flow produces — stayed a call to an undefined subcircuit, so
  the compare ran with no reference devices and one `reference.unresolved_subckt_call`
  error per included card. Every included file is now converted like the top-level text
  and read back from a scratch copy (removed after the read; nothing on disk is modified,
  and `environment.reference_sha256` still hashes the top-level file), so the compare
  comes out as it would for one flat reference. `.option scale` is one scale for the
  whole closure. An included file the converter refuses is read as written and named in a
  `klt: warning:` line on stderr, so a netlist that compared before is not broken by a
  card in a file beside the reference. The `klayout-runset` engine still converts the
  top-level file only.
