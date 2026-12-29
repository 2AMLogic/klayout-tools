- **CI wall-clock budget: `Native engines (Rust)` is gated on a re-measured 480 s ceiling** (#11924).
  The job had outgrown its 240 s fallback, and because it is skipped on most
  merge groups its limit moved between that and a rolling figure. A new
  `fixed_basis_jobs` list in `.github/ci-wall-clock-budget.json` pins a job to
  its committed row.
