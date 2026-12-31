- `klt sta` accepts a SPEF with a structural Verilog netlist, including a
  `min`/`nom`/`max` SPEF map across Liberty corners. Each session reports its
  annotation evidence, and `--check` detects edits to the SPEF. The geometry
  source is `netlist_estimate` and the clock is ideal. Omit explicit wire-load
  settings when supplying a SPEF. See [the STA guide](docs/cli/sta.md). (#12352)
