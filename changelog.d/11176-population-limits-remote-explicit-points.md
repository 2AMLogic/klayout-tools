- **`remote` / `batch` workers accept `population_limits` with explicit Monte
  Carlo points** (#11176). Fleet shards, and single jobs declaring
  `monte_carlo.mismatch_scale` or a non-default `seed_scope` / `seed_mode`,
  were refused with "population_limits requires request.monte_carlo". The
  bound is now left out of the forwarded document and graded by the client.
