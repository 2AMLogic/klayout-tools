- **`klt sta` declares port-less virtual clocks for an external asynchronous
  domain** (#10192). `constraints.virtual_clocks` (`[{name, period_ns}]`) emits
  `create_clock -name <n> -period <p>` with no source object, and
  `input_delays[].clock`, `output_delays[].clock` and `clock_groups` may name
  it like a port clock while the primary port clock stays the default I/O
  clock. An input launched by a clock that never enters the block can now be
  constrained against that clock in its own asynchronous group, so its first
  synchronizer flop leaves `unconstrained_endpoints` and
  `constraint_completeness.status` reaches `complete` without a
  `false_path_from` cut, which leaves the capture pin on that list. Invalid
  periods, repeated names, a name already taken by a port or generated clock
  and undeclared references are request errors. A request without the field
  generates the previous Tcl byte for byte; the declared clocks are echoed as
  `clock_targets.virtual_clocks`.
