- **`klt place-and-route` times a generated clock with its source delay even
  without a clock tree** (issue #10707). A generated clock taken from a flop
  arrives at its registers late by that flop's CLK->Q delay whether or not
  CTS built it a tree, but `cts` only switched to propagated clocks once a
  tree existed or a divider feedback path was found. A generated clock whose
  net `clock_tree_synthesis` skipped was therefore repaired and reported with
  ideal clocks: a two-flop sky130 divider reported +0.22778 ns of hold and no
  violation on a routed design where `klt sta` with `propagated_clock: true`
  gave -0.06215 ns and one, and no hold cell was inserted. With a generated
  clock declared and a clocked register to time, the `cts` script now
  switches to propagated clocks before its own setup and hold repair and
  keeps them so, so `clock_mode` reads `"propagated"` from `cts` on and the
  `route`, `corners[]` and `spef_sta` numbers follow. **The numbers move for
  any run with a generated clock that built no tree**: on that divider `route`
  now inserts a hold cell and reports +0.2277 ns, within 0.01 ns of `klt sta`,
  and `spef_sta.worst_slack_ns` matches it. A design with a violated setup
  path now reports the hold violation hold repair left alone rather than
  hiding it. Root-clock-only designs are unchanged, and a treeless one still
  reports `"ideal"` throughout. Additive: no `schema_version` bump.
