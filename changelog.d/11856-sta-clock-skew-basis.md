- **`klt sta` labels what `clock_skew_ns` describes** (#11856). The engine
  propagates the clock network for the skew metric even when the clocks are
  ideal, so a gated clock in `verilog` mode could report nanoseconds of skew
  beside slacks timed with none. The new `clock_skew_basis` field (top level
  and each `corners[]` entry) reads `"propagated_not_in_slacks"` under
  `clock_mode: "ideal"` and `"propagated_in_slacks"` under `"propagated"`, and
  text output notes the former. `clock_skew_ns` keeps its value. As with any
  additive field, a previously committed report reads `drifted` under
  `--check --rerun` until regenerated.
