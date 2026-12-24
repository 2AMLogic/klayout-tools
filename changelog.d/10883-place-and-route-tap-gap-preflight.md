- **`klt place-and-route` warns before any stage when standard-cell
  masters are wider than the tap-cell gap** (#10883). A `request.power`
  run fixes its tap cells in every row before placement, so a master wider
  than the gap between two neighbours does not fit between them, yet
  `repair_design`, `repair_timing` and `clock_tree_synthesis` can still
  select it. On both 5 V gf180mcu libraries the built-in
  `tapcell -distance 15` leaves a 28 um gap. `gf180mcu_fd_sc_mcu9t5v0` has
  eight masters wider than it and `gf180mcu_fd_sc_mcu7t5v0` nine. The run
  then failed at the `place` stage with `DPL-0701` and nothing named the
  cause. The warning derives the gap from the resolved LEFs with OpenROAD's
  own tapcell arithmetic, lists every selectable master by full name, and
  points to `library.dont_use`. It appears on stderr before the first stage
  and in a successful response's `warnings`. The run proceeds after a
  warning. See “Masters wider than the tap-cell gap” in
  `docs/cli/place-and-route.md`.
