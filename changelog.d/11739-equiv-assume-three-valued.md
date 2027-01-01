- **`klt equiv` can assume a condition on the inputs, and compare unknown bits**
  (#11739). On the default `"yosys"` engine, `request.assume` (a 1-bit Verilog
  expression over `gold`'s inputs, e.g. `"sel != 3"`) proves the pair equal only
  where it holds (selects such as `a[0]` are refused; mask the whole port
  instead); one that cannot be applied is an error, and one no input
  satisfies is `"inconclusive"`, never `"equivalent"`. `request.three_valued:
  true` compares an `x` output bit as a value of its own, so `x` against `0` is
  no longer `equivalent`; it is `"inconclusive"` over tri-state logic. The
  default is unchanged and still solves an `x` that comes out of logic as `0`.
  The report echoes either field, `--check` / `--rerun` report a changed one as
  drift, and `"yosys-sequential"` refuses both. Both combine with
  `ignore_gold_x` (#11742). Under either of those two, a `case` without a
  `default` is refused as a latch, and a memory read whose address can be `x`
  or out of range (including a negative signed index or an index lost when
  Yosys converts an unpacked array to registers), or a
  bit-index write whose index can be `x`, is `"inconclusive"`, as is any
  `casex`, a `casez` with potentially overlapping arms, a `casez` beside
  an undriven net or a `z` in logic, or a two-state
  SystemVerilog type (a constant set to a literal that nothing can override
  excepted). Note that both names were
  previously ignored: a request that already carried one now has it applied.
