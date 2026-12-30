- **`klt equiv` can treat an `x` on the gold side as don't-care** (#11742).
  The new request field `ignore_gold_x` (`"yosys"` engine only, off by
  default) relaxes the proof for exactly the gold output bits that are `x`
  under each input, so a gate netlist that resolves RTL's undefined values no
  longer ends in `counterexample`; a gate-only `x` or a wrong defined bit
  still does. The report then carries `ignore_gold_x: true` and
  `gold_x_outputs` (the gold outputs that can be `x`; `null` when that was
  not established), and `--check` / `--rerun` report a changed policy as
  drift.
