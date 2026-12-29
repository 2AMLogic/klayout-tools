- **`klt place-and-route` keeps ASAP7 hold buffers for hold repair** (#11927).
  `HB*xp*_ASAP7*` is now excluded by default for `asap7sc7p5t_rvt`,
  `asap7sc7p5t_28_R` and `asap7sc7p5t_28`, and lifted while hold is repaired,
  so placement and repair results on ASAP7 can differ from earlier releases.
  An explicit `library.cts_buffer` naming one of these cells is still used for
  the clock tree.
  `cell_exclusions` gains `lifted_for_hold_repair` for these libraries. On the
  same libraries, `library.dont_use` patterns with `[...]` classes now take
  effect in OpenROAD.
