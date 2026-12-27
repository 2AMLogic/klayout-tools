- `klt sim` now stages relative includes from the directory ngspice selects
  when a previously read path contains a space, semicolon or comma. Local
  deck copies and resume keys use the same search order. The includes of a
  symlinked `.lib` file are searched beside the real file, and ship with it
  when the link leads into the PDK. Unsupported search-path syntax is
  reported before upload, and so is a file included twice whose own includes
  name different files on each read. A second path to an already read file,
  for example through a symlink, adds its directory to the search too, so an
  off-host job no longer ships a different file or refuses a netlist that
  runs locally (#10634, #10625).
