- **`klt sim` refuses a `netlist_overrides.subckt` replacement that the
  corner's own model cards defeat** (#10631). #10626 refused a replacement
  shadowed by a `.lib` line in the netlist, but `klt sim` writes the corner's
  cards ahead of the netlist: the `.include` of `models.param_file`, then the
  `.lib` cards selecting `models.lib` or `corners.process[].sections[].lib`.
  ngspice keeps the first of two same-named definitions, so a `.subckt` in any
  selected section won over the replacement and the run reported `pass` while
  simulating the library's subcircuit. Such a request now exits nonzero before
  anything runs, with a message naming the file, line and section; with
  several corners, one section that defines the name is enough. The
  replacement stays in effect for a section that does not define it.
  `environment.netlist_overrides.subckt[].not_scanned` now also lists a file
  ahead of the replacement that a selected section names and `klt` cannot
  read (no `schema_version` bump).
