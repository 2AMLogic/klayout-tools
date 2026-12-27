- **`klt equiv` (`yosys` engine) no longer reports a `counterexample` with an empty `counterexample.diverging_outputs` when the difference is an `x` against a value** (#11255).
  The list was built from the solver's signal table alone, and `sat`
  without `-enable_undef` prints an `x` output as `0`: `4'bx` against
  `4'd0` gave `status: "counterexample"` with `diverging_outputs: []`,
  and a design differing on `p` (`x` against `0`) and on `q` (`1` against
  `0`) listed only `q`. Only the nested `simulation.diverging_outputs`
  showed the difference. When the Icarus replay confirms the
  counterexample, the list is now the sorted union of the solver's own
  and the replay's, so it reads `["y"]` and `["p", "q"]` in those two
  cases. An output whose `gold_outputs`/`gate_outputs` values are equal
  can therefore appear in the list; those two fields stay the solver's
  model, and the replayed bits are in `simulation.gold_outputs` /
  `gate_outputs`. Verdicts and field shapes are unchanged, and so is the
  list when the replay could not run or did not reproduce the
  divergence.
