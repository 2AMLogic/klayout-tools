- **`klt sta` applies `clock_uncertainty_ns` to every clock of the session**
  (#10934, 2026-12-24; additive — **no** `schema_version` bump).
  `constraints.clock_uncertainty_ns` emitted its `set_clock_uncertainty` lines
  on the primary clock only, so on a request with `constraints.clocks`,
  `virtual_clocks` or `generated_clocks` every path captured by another clock
  was timed with zero uncertainty while the response's `clock_uncertainty`
  block still said `applied: true`. The lines are now emitted, per requested
  side, for every clock the session creates -- the primary clock, each
  secondary port clock, each virtual clock and each generated clock (its
  explicit `name` or the default `klt_gen_clk_<i>`) -- once the clocks are
  declared, in both input modes and every analyzed corner; a single-clock
  request generates the same Tcl as before. **Behaviour change:** an existing
  multi-clock request that sets the field now reports a lower setup and hold
  slack on its non-primary domains (on the pinned engine's two-flop fixture a
  0.3 ns uncertainty moves the secondary domain's input path from
  32.6034 / 0.32558 ns to 32.3034 / 0.02558 ns). An applied `clock_uncertainty`
  block gains a `clocks` array naming exactly the derated clocks, in creation
  order; `{"applied": false}` is unchanged. `sdc_check` compares
  `set_clock_uncertainty` per clock against the value now applied: an SDC
  giving the same value on a secondary, virtual or generated clock is no
  longer drift, and one that omits a clock the request derates is, as one
  mismatch per requested side.
