- **`klt sim` refuses a `netlist_overrides.subckt` replacement that ngspice
  would not use** (#10626). ngspice keeps the first of two same-named
  definitions. When a `.lib` line ahead of the netlist's own `.subckt` selected
  a section that also defines it, the run reported `pass` and recorded the
  override while simulating the library's subcircuit. Such a request now exits
  nonzero before anything runs, and the message names the library file, line and
  section. The same applies to an `.include` under the PDK root, and to a
  replacement file that defines another overridden name first. A `.lib` line
  after the definition, or a section that is not selected, is accepted as
  before. If a file ahead of the replacement cannot be read on this host,
  `environment.netlist_overrides.subckt[].not_scanned` lists it (new optional
  field, no `schema_version` bump).
