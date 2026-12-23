- **`klt sim` stages model dependencies with `models.param_file` read first,
  as the corner deck does** (#10637). The deck includes the parameter file
  before the netlist, so ngspice searches its directory, and those of its own
  includes, ahead of the netlist's. With `options.stage_model_inputs` the
  stager searched the netlist's directories first, so a relative dependency
  present in both places shipped the other file without a message: the issue's
  deck measured 2.001 mA raw and 1.001 mA staged. The model closure is now read
  in the deck's order, for fresh and captured netlists alike. A relative
  `.include` or `.lib` of the netlist itself that the parameter file's
  directories would shadow is refused by name before submission. A directory
  that ngspice stops searching, such as one with a comma, quote or space in its
  name, is not searched ahead of the netlist's.
