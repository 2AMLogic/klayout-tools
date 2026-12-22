- Curated DRC rules can check merged boundary edges for 45° or 90° orientation
  steps (#10389). Sky130 reports the unchecked Magic `x.2` edge direction in
  `coverage.approximated_rules` when a diffusion, tap or local-interconnect
  corner-angle rule runs.
