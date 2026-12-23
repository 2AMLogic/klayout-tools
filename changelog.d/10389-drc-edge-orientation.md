- Curated DRC rules can check merged boundary edges for 45° or 90° orientation
  steps (#10389). Sky130 reports the unchecked Magic `x.2` edge direction in
  `coverage.approximated_rules` when a diffusion, tap or local-interconnect
  corner-angle rule runs. This changes the curated sky130 deck content hash
  from `28d58da2…` to `9ed4b5a0…`. Regenerate sky130 reports and update
  `--expect-deck-hash` pins. For a report with the old hash, `klt drc --check`
  exits 3 and `klt signoff` reports `deck_drift: stale` on the citation.
