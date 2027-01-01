- `klt equiv` (`yosys-sequential` engine with an `fsm_encoding` map) no longer
  reports `equivalent` when a gated clock loads a register in a state where
  the RTL holds the register and leaves the enable undefined (`x`) (#12502).
  Stage 1 propagates an undefined clock when loading and holding could
  differ. A retry first unpairs the logic that can pass the RTL's `x` to a
  gate clock, so that the gate reads its own enable. Nets that store a value
  on either side stay paired, including a register the netlist stores
  inverted. Output ports stay paired too. If the RTL leaves such a port
  undefined, the run can be `inconclusive` with the new warning
  `fsm_clock_reads_output_port`. Each mapped pass also writes
  `equiv_seq_pair.json`. The stage-1 proof version is now 6, so `--resume`
  does not adopt a stage-1 record an earlier build committed.
