- **`klt sim` refuses a netlist library's dependency that the corner's model
  library shadows when staging models** (#10642). The generated corner deck
  puts the model's `.lib` cards before the netlist's `.include`, and ngspice
  expands `.lib` cards in deck order, so it searches every model directory
  before a netlist library resolves its own relative targets. With
  `options.stage_model_inputs` the stager read the netlist's libraries before
  any model file and shipped the copy beside the netlist library without a
  message: the issue's deck measured 2.001 mA raw and 1.001 mA staged, for
  fresh and captured netlists alike. Staging now refuses such a target by
  name, with the file the deck would load and the one it had resolved. A
  file read with the deck keeps priority, and one file reached through both
  directories is not ambiguous.
