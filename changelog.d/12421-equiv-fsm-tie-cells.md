- Fixed a false `fsm_reset_mismatch` in `klt equiv` with `yosys-sequential`
  and `fsm_encoding`. Flattening both designs before cleanup preserves the
  constants that tie cells and submodules drive on unread wire bits, and the
  reset check no longer compares an internal bit that only one side drives,
  which the induction skips too. It also accepts a tie cell where the gold bit
  is `x`, for example on the argument wires of an inlined Verilog function
  (#12421).
