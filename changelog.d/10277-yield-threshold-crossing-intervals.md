- **`klt yield-threshold` says what `crossings` estimate** (#10277, docs and
  a regression test — no payload change). `corners[].crossings` reports the
  crossings of the piecewise-linear interpolation through the sampled
  response levels, not of the true response between them. `p16`, `p50` and
  `p84` therefore carry an interpolation error that more trials at the same
  levels do not remove, and their `ci` — the crossing rule applied to the
  pointwise Clopper-Pearson curves — reflects the sampling uncertainty in
  that interpolated crossing only; it is not a `confidence`-level interval
  for the interpolated crossing or for the true response quantile. On a grid
  coarse relative to the transition `p16` and `p84` are biased outward and
  `p84 − p16` overstates `2 · sigma`: for a normal response on a 1.5 σ grid
  the interpolated 16 % crossing sits at −1.18 σ against a true −0.99 σ, so
  the spread reads about 18 % high while `ci` still narrows with more
  trials. `docs/cli/yield-threshold.md` now explains both, and that
  `goodness_of_fit.link_consistent: true` means the normal link was not
  rejected rather than confirmed — with small expected counts the
  chi-square reference is approximate and the test has little power. A new
  test pins the verdict boundary: `p_value == 1 − confidence` is not a
  rejection.
