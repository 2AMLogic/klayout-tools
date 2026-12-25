- **`klt synthesize` can keep registers out of ROM and memory read ports**
  (#11130). The new opt-in `request.synthesis.memory_nordff` adds Yosys's
  `synth -nordff`, so an address register in front of a `case` table stays in
  the netlist and `klt equiv`'s `yosys-sequential` register-transition check can
  map it. The report records `synthesis.memory_nordff` and `--check` compares
  it; without the option the generated script is unchanged. The check's
  `incomplete register map` reason now names ROM read-port absorption and FSM
  re-encoding as possible causes when the gate has more registers than gold.
