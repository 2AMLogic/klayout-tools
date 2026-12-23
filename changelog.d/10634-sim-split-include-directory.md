- `klt sim` now stages relative includes from the directory ngspice selects
  when a previously read path contains a space, semicolon or comma. Local
  deck copies and resume keys use the same search order. Unsupported
  search-path syntax is reported before upload (#10634).
