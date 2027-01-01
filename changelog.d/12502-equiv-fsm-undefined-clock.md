- `klt equiv` (`yosys-sequential` engine with an `fsm_encoding` map) no longer
  reports `equivalent` for a gate whose clock gate loads a register in a state
  where the RTL leaves the enable a don't-care (`x`) and holds it (#12502).
  In a map-based proof a flip-flop whose clock is undefined is now undefined
  instead of holding its value, and a pass that leaves cells unproven stops
  pairing the nets of the gate's clock logic, so a correct gate still proves.
  An output port that reaches a gate clock stays paired: where the RTL leaves
  it undefined the run is `inconclusive`, with the new `warning`
  `fsm_clock_reads_output_port` naming the port. Each mapped pass also writes
  `equiv_seq_gate.json`. The stage-1 proof version is now 6, so `--resume`
  does not adopt a stage-1 record an earlier build committed.
