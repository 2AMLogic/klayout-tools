- **`klt sim` resolves a `crossings.signal` that names a bracketed node**
  (issue #9210, 2026-12-07, no JSON shape change): `"v(Q[0])"` is legal in a
  `.meas ... FIND v(Q[0])` card, but the `let` that dumps the crossing series
  read `v(Q[0])` as the vector `Q` indexed by `[0]`, so every such
  measurement came back `status: "error"` with a `measurement` diagnostic
  after the whole grid had run, while the `.meas` on the same node passed and
  `--dry-run` reported the request valid. The generated `let` now quotes each
  bracket-bearing node argument of a `v(...)` reference (`v("Q[0]")`), inside
  arithmetic and differential forms too, and never quotes twice; a vector
  index after the closing parenthesis stays outside the quotes. The `save`
  card (`options.save_vectors` discovery included) and the diagnostics keep
  the request's own spelling, a genuinely missing signal is still a
  `measurement` diagnostic that leaves the other measurements alone, and a
  signal without a bracketed voltage node renders exactly as before. No
  alias-node workaround is needed. See `docs/cli/sim.md`, "Threshold-crossing
  time series".
