- **Fixed** (#10343, additive — `klt sim` `schema_version` unchanged): an
  off-host (`remote`/`batch`) job and the local resume key read an unquoted
  `.include`/`.inc` target as the first token after the keyword, which is all
  ngspice reads of it, and write the rest of the line back unchanged.
  `.include dut.spice * note` used to ship a file literally named
  `dut.spice * note` (or refuse a deck that runs locally), a glued `$c` was
  recorded as a `$VAR` target for the runner, and
  `.include sub dir/dut.spice` shipped a file the local run never loads; that
  one is now refused naming `sub`. A directive behind a UTF-8 BOM is matched,
  so a nested file that opens with one no longer leaves its first-line
  include unshipped.
