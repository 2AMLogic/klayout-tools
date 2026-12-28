- **`klt place-and-route` accepts `constraints.generated_clocks`** (#10034). A divided
  clock driven by a register (a toggle flip-flop's Q) is declared in `klt sta`'s shape
  (`source`, `pin`, `divide_by` or `edges`). Every session that re-emits the root
  clocks emits `create_generated_clock`, the generated clock's pin is a CTS root, and
  its domain is timed by `repair_timing` and the corner sweep. The additive response
  fields `generated_clocks` and `timing_coverage` report the measured generated clocks
  and the registers no in-flow clock reaches; a positive count also adds a `warnings[]`
  entry, so a partial sweep no longer reads as a clean one.
