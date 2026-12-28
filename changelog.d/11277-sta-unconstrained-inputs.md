- **`klt sta` reports input ports that have no arrival** (#11277). A third
  `constraint_completeness` record, `unconstrained_inputs`, counts the input ports
  that lack an input delay on at least one bound — a port with no delay for both
  bounds, a `min_ns`-only or `max_ns`-only entry for the missing one — with a
  `{port, bounds}` sample capped at `sample_limit`. The session inventories
  `[all_inputs]` (bus bits and `inout` ports individually) and the request's own
  delays judge each port: the scalar `input_delay_ns` default and an entry against
  any declared clock count as an arrival, clock ports, `false_path_from` ports and
  ports with both `false_path_edges` cut are excluded, and a one-edge cut is still
  checked. Any missing bound makes `constraint_completeness.status` read
  `"incomplete"`, so a request that used to read `"complete"` — an undelayed
  asynchronous reset, an input no entry names — can now read `"incomplete"` while
  every slack field keeps its value; a check that could not run reports
  `count: null`. `klt signoff`'s `sta_constraints_incomplete` shortfall carries the
  new count under `require_complete_constraints`.
