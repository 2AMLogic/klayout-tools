- **`klt sim` runs a `netlist_overrides` or `mismatch_sensitivity` copy on the files the original netlist loads** (#10288).
  Both features run a rewritten copy of the netlist's include closure. The copy
  resolved each nested relative include beside the file carrying it, where
  ngspice searches the netlist's directory first, so the run could read a
  different parameter or model file, or stop on a missing include. When the
  overridden `.subckt` sat in a nested file found only beside the netlist, the
  override was not applied at all, although the report listed it. The copies
  now take every `.include` and `.lib` target from one walk of the original
  files, in ngspice's search order. A file the feature does not edit is copied
  too when leaving the netlist's directory, or adding the replacement's, would
  change what it loads. An override whose definition the rewritten netlist
  would not read is refused before any corner runs.
  Relative `.lib` references of the netlist now work under `netlist_overrides`.
  The walk also follows a nested target that starts with `$NAME`, which ngspice
  expands from its environment, and searches the directory of a second path
  (a symlink) to a file already read. The first also applies to the
  include-expanded copy, the second to every copy `klt sim` runs.
