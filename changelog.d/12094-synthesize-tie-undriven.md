- **`klt synthesize` can tie the undriven nets of its netlist** (#12094). The
  new opt-in `request.synthesis.tie_undriven: "zero"` drives the bits the
  open-input scan identifies unambiguously under `structural.undriven_nets` with the
  library's tie-low cell, so RTL that must not be edited no longer needs a
  hand-edited netlist before `klt place-and-route`. The report lists each bit
  in `tied_undriven`, counts the tie cells in `instance_count`, `area_um2` and
  `netlist_sha256`, and records the option under `synthesis`. Open input pins
  are not tied, nor is a bit the netlist's declarations do not identify
  exactly, and a Liberty without the tie-low driver is an error. Without the
  option no netlist changes, though the scan now resolves negative vector
  indices (`[-1:0]`) and names those bits. With
  `--verify-equivalence`, the default engine refuses a tied bit that reaches
  an output, because the RTL leaves it undriven; `yosys-sequential` reads it
  as 0.
