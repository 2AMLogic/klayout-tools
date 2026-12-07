- **`klt sim` resolves a bracketed node in every measurement form that dumps
  a request-supplied signal through a `let`** (issue #9243, 2026-12-07, no
  JSON shape change): #9210 fixed `crossings.signal`; its four sibling forms
  carried the same defect -- `step_resolution.signal`, the `settled` clock and
  `settled.mean.signal`/`settled.peak.signal`, `cycle_mean.signal` and
  `cycle_mean.align`, and `eye.signal`. `"v(Q[0])"` is legal in a
  `.meas ... FIND v(Q[0])` card, but each form's `let` read `v(Q[0])` as the
  vector `Q` indexed by `[0]`, so a bus-indexed node came back
  `status: "error"` with that form's `measurement` diagnostic
  (`[step_resolution_vector_missing]` and its siblings) after the whole grid
  had run, while `--dry-run` reported the request valid and a `crossings` on
  the same node passed. Each `let` RHS now goes through the same `let_rhs()`
  quoting as `crossings` (`v("Q[0]")`), inside arithmetic and differential
  forms too. The `save` card (`options.save_vectors` discovery included), the
  diagnostics and the report keep the request's own spelling, and a signal
  without a bracketed voltage node renders exactly as before. See
  `docs/cli/sim.md`, "Bracketed node names".
