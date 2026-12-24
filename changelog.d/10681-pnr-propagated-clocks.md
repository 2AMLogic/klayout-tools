- **`klt place-and-route` times the routed design with propagated clocks**
  (issue #10681). `cts` switched to propagated clocks, but the `route` stage,
  its corner sweep and the `post_route_spef` session declared the clocks again
  as ideal, so their slacks ignored the clock tree's insertion delay and skew
  and could read too pessimistic or too optimistic. Those sessions now use the
  mode `cts` measured. **The `route`, `corners[]` and `spef_sta` slacks,
  violation counts and `fmax_mhz`, and the SDF `post_route_sdf` writes, move
  for any run with a clock tree**; a run whose `cts` stage builds none keeps
  its numbers and its later scripts. `spef_sta` now matches `klt sta` with
  `propagated_clock: true` on the same DEF, SPEF and constraints. A new
  `clock_mode` field (`"ideal"` or `"propagated"`) states the mode at top
  level, on every `stages[]` entry and in `spef_sta`. `--resume` over an older
  work directory runs `cts` and `route` again when the request declares a
  clock. With several sweep corners, `worst_setup_slack_ns` and
  `worst_hold_slack_ns` are now the worst values in `corners[]`: the session
  that loads every corner at once mixes corners when it times a propagated
  generated clock. Additive: no `schema_version` bump.
