- **`klt sim` refuses a netlist library's dependency that the corner's model
  library shadows when staging models** (#10642). The generated corner deck
  puts the model's `.lib` cards before the netlist's `.include`, and ngspice
  expands `.lib` cards in deck order, so it searches the directories the
  corner's model sections read before a netlist library resolves its own
  relative targets. With `options.stage_model_inputs` the stager resolved the
  netlist's libraries without the models and shipped the copy beside the
  netlist library without a message: the issue's deck measured 2.001 mA raw
  and 1.001 mA staged, for fresh and captured netlists alike. Staging now
  reads those libraries both ways for each corner and refuses a target by
  name, with both files, when the lines loaded differ. A second copy that
  changes nothing, such as a local copy of the PDK's models, is accepted.
