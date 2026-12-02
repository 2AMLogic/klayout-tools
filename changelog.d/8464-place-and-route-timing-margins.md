- **`klt place-and-route`: `constraints.setup_margin_ns` / `hold_margin_ns`
  drive `repair_timing`'s own `-setup_margin`/`-hold_margin`** (#8464):
  `repair_timing` ran only in `place` (setup + hold) and `cts` (`-hold`),
  each right after `estimate_parasitics -placement`, and the request had no
  way to ask it for slack margin — so a route whose in-flow `corners[]` read
  met at every corner could still fail `klt sta` on its extracted SPEF at a
  slow low-voltage corner (one gf180mcu block: `+0.97 … +1.39 ns` in-flow
  versus `−0.13 … −0.51 ns` on SPEF at `ss_125C_1v62`), and the only lever,
  a longer `clock_period_ns`, shifted every reported slack, `fmax_mhz` and
  `spef_sta` with it. Each field is independently optional, a finite number
  `>= 0` when given, and requires a clock (an unconstrained run skips
  repair). Both flags are appended to `place`'s `repair_timing` and to
  `cts`'s `repair_timing -hold`, whose setup margin protects the slack
  `place` built from hold-buffer insertion. Reported slack is unchanged:
  the corner sweep and the `post_route_spef` pass still measure true slack
  against `clock_period_ns`. The response gains an additive top-level
  `timing_repair` block (`setup_margin_ns`, `hold_margin_ns`, and
  `parasitic_basis` — `"placement"` when a constrained run reached `place`
  or later, `null` when no repair ran) so a consumer can cite, next to
  `corners[]`, what the repair was enforced against. Omitted, the generated
  Tcl is byte-identical and every number is unchanged. No `schema_version`
  bump. See `docs/cli/place-and-route.md` "Timing-repair margins".
