- **`klt place-and-route` can bound detailed routing when it does not
  converge** (#11677). `route_detailed_iterations` (`0..64`) is passed as
  `detailed_route -droute_end_iter` and `route_disable_via_gen` (boolean)
  as `-disable_via_gen`, on every `detailed_route` call: the initial pass,
  each antenna-repair reroute and the `--eco` route. Iteration 0 is the
  initial route, so `0` is the initial pass alone; omitted emits no flag and
  leaves the Tcl unchanged. A bounded run that still has violations is
  `status: "ok"` with a nonzero `route_drc_violation_count` and
  `congestion.detailed_route.converged: false`, not an engine error. A
  non-integer iteration count (a boolean included), a value outside `0..64`
  or a non-boolean switch is a request error naming the field before
  OpenROAD runs. Both are echoed in `applied` and honored under
  `--backend batch`. See "Bounding detailed-route iterations" in
  `docs/cli/place-and-route.md`.
