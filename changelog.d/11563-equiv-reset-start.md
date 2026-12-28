- **`klt equiv` (`yosys-sequential` engine) can start its counterexample search from a reset the request names, so a real change on a design with a reset is reported as `counterexample` instead of `inconclusive`** (#11563).
  Stage 2 searched from the all-zero register state, and its replay starts
  from `x`, so a trace whose divergence only the zero state showed never
  reproduced: on a design with a reset the search had no reason to assert
  one, the replay held every register at `x`, and the run exited 4
  (`inconclusive`) with `counterexample_not_reproduced`. A request may now
  name the reset, `"reset": {"input": "<port>", "active_level": 0 | 1}`.
  The search holds it active for three cycles while every clock input is
  driven `0, 1, 0`, proves the `induction_depth` cycles after them, and the
  trace it reports begins with those cycles (`counterexample.reset_cycles`:
  `3`), so the replay reaches the reset state through the design's own reset
  logic and reproduces the divergence. No register is forced to a value: a
  divergence is still `counterexample` only when the replay reproduces it,
  and a pair that is equal after reset stays `inconclusive`. The report
  echoes the request's `reset`; `--check` compares it and `--resume` covers
  it in the stage fingerprint. The field is ignored by the `"yosys"` engine.
