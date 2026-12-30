- **`klt synthesize` can flatten the hierarchy before mapping** (#11986). The
  new opt-in `request.synthesis.flatten` runs Yosys's `flatten` ahead of
  `synth` and ABC, so combinational paths that cross module boundaries are
  optimized as one. `(* keep_hierarchy *)` modules stay separate. The report
  records `synthesis.flatten` and `--check` compares it; without the option the
  generated script and report are unchanged.
