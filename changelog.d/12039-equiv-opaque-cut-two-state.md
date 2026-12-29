- **`klt equiv` can prove around a macro whose read data gates a clock**
  (#12039). `request.opaque_cut_two_state_outputs: true` states that no cut
  macro output is ever `z` or `x`, which lifts the `opaque_cut` refusals for
  macro outputs reaching a clock, reset, `if` condition or memory control, or a
  macro input through logic. Off by default. The report records it as
  `opaque_cut.assumes_two_state_outputs`, and `--check`, `--rerun` and
  `--resume` treat it as part of the request.
