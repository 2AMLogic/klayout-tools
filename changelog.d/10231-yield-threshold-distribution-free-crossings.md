- **`klt yield-threshold` reports a distribution-free threshold beside the
  probit fit** (#10231, additive — `schema_version` unchanged). A converged
  fit whose response is not a normal CDF in the stimulus could be told apart
  only through the Pearson `p_value`, which the verb itself marks unreliable
  as soon as one expected count is below 5. Each corner now carries
  `crossings` — the stimuli where the empirical proportion deciding high first
  reaches 16 %, 50 % and 84 %, linearly interpolated, with bounds from the
  per-level Clopper-Pearson curves — computed from `levels[]` alone, so
  `separated` and other unfitted corners have it too; and
  `goodness_of_fit.link_consistent` (`p_value >= 1 - confidence`, `null`
  without a `p_value`) decides the link whatever `reliable` says. Quote the
  probit `mu`/`sigma` when `link_consistent` is not `false`, and the crossings
  otherwise. The latch-offset corner from the issue (6/40, 3/40, 29/40, 30/40,
  40/40 deciding high from 0.30 V to 0.50 V) reads `fit.status: ok`,
  `link_consistent: false`, `p50 = 0.383 V`. Text output gains a `crossings:`
  line per corner and a `link rejected` note on the gof line. The
  Clopper-Pearson interval moves, unchanged, from `probit.py` to the new
  `probit_empirical.py` so that the size-capped `probit.py` can carry the
  additions. Existing fields, `status`, exit codes and `limits` grading (still
  on the probit `sigma_ci.upper`) are unchanged.
