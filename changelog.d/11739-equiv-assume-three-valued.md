- **`klt equiv` can assume a condition on the inputs, and compare unknown bits**
  (#11739). On the default `"yosys"` engine, `request.assume` (a 1-bit Verilog
  expression over `gold`'s inputs, e.g. `"sel != 3"`) proves the pair equal only
  where it holds; one that cannot be applied is an error, and one no input
  satisfies is `"inconclusive"`, never `"equivalent"`. `request.three_valued:
  true` compares an `x` output bit as a value of its own, so `x` against `0` is
  no longer `equivalent`. The default is unchanged and still solves `x` as `0`.
  The report echoes either field, `--check` / `--rerun` report a changed one as
  drift, and `"yosys-sequential"` refuses both. Both combine with
  `ignore_gold_x` (#11742). Note that both names were
  previously ignored: a request that already carried one now has it applied.
