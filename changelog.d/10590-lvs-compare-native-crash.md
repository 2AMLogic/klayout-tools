- `klt lvs` supervises the KLayout netlist comparison with or without a
  compare timeout. If the worker dies during comparison, the CLI exits 1
  with an empty stdout and a diagnostic naming the stage and whether
  top-level pin anchoring was enabled (#10590).
