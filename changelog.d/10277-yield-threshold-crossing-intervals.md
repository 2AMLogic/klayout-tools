- **`klt yield-threshold` says what `crossings` estimate** (#10277, docs and
  a regression test — no payload change). `corners[].crossings` reports the
  crossings of the piecewise-linear interpolation through the sampled
  response levels, not of the true response between them. `p16`, `p50` and
  `p84` therefore carry an interpolation error that more trials at the same
  levels do not remove, and their `ci` — the crossing rule applied to the
  pointwise Clopper-Pearson curves — reflects the sampling uncertainty in
  that interpolated crossing only; it is not a `confidence`-level interval
  for the interpolated crossing or for the true response quantile. On a grid
  coarse relative to the transition, interpolation can bias `p16` and
  `p84` outward and inflate `p84 − p16` as an estimate of `2 · sigma`.
  The error depends on the spacing and placement of the levels relative
  to the crossings. For a normal response on a uniform 1.5 σ grid with a
  level at the median, the population CDF's interpolated 16 % crossing
  sits at −1.18 σ relative to the median against a true −0.99 σ, so the
  estimated spread of 2.35 σ exceeds the true 1.99 σ by about 18 %.
  The sampling intervals `ci` still narrow with more trials.
  `docs/cli/yield-threshold.md` now explains both, and that
  `goodness_of_fit.link_consistent: true` means the normal link was not
  rejected rather than confirmed — with small expected counts the
  chi-square reference is approximate and the test has little power. A new
  test pins the verdict boundary: `p_value == 1 − confidence` is not a
  rejection.
