- **`klt yield` grades per-operating-point binary counts with named
  criteria** (issue #9989). A sample-set entry that carries `criteria`
  instead of `samples` is a count entry: the caller's seeded simulation
  already produced the counts (`numerator` events in `denominator` trials),
  and each criterion names its sample unit, the statistic it compares --
  `observed`, or the `lower_bound`/`upper_bound` endpoint of the two-sided
  exact (Clopper-Pearson) interval -- a strict or inclusive comparator
  (`<`, `<=`, `>`, `>=`) and the literal threshold. The comparison is made at
  full precision, so for 1 error in 40 trials a strict upper-endpoint
  criterion fails when its threshold equals the emitted endpoint and passes
  above it, and for 2 losses in 100 attempted transactions an observed loss
  ceiling of `0.02` passes on equality while `0.019` fails. Criteria at one
  operating point may use different denominators. The report carries each
  criterion's counts, unit, statistic, value, comparator, threshold and
  verdict with its exact interval, confidence level and the precision
  qualification evaluated on that criterion's own denominator, and carries
  through a supplied `seed`, `stop` outcome and a `negative_control` counted
  as a distinct population. A failed criterion fails the run (exit `3`); an
  invalid count pair (a zero denominator, a numerator above it) is an error
  (exit `1`). The existing sample-array `limits.target_yield` comparison is
  unchanged, including passing on equality. Additive: `operating_points` is
  added to the `klt yield` payload only when count entries were graded; no
  `schema_version` bump.
