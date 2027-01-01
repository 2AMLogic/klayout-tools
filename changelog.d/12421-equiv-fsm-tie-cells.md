- Fixed a false `fsm_reset_mismatch` in `klt equiv` with `yosys-sequential`
  and `fsm_encoding`. Flattening both designs before cleanup preserves the
  constants that tie cells and submodules drive on unread wire bits, and the
  reset check no longer compares an internal bit that only one side drives,
  which the induction skips too. Like the induction, it also accepts any gate
  value on an internal bit while the gold bit is `x`, for example a don't-care
  in the reset state or the argument wires of an inlined Verilog function. A
  bit that reaches the clock of a gate flip-flop is still compared exactly
  (#12421).
