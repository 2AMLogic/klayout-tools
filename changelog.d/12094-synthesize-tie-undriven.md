- **`klt synthesize` can tie the undriven nets of its netlist** (#12094). The
  new opt-in `request.synthesis.tie_undriven: "zero"` drives every bit the
  open-input scan would report under `structural.undriven_nets` with the
  library's tie-low cell, so RTL that must not be edited no longer needs a
  hand-edited netlist before `klt place-and-route`. The report lists each bit
  in `tied_undriven`, counts the tie cells in `instance_count`, `area_um2` and
  `netlist_sha256`, and records the option under `synthesis`. Open input pins
  are not tied. Without the option nothing changes. With
  `--verify-equivalence`, the default engine refuses a tied bit that reaches
  an output, because the RTL leaves it undriven; `yosys-sequential` reads it
  as 0.
