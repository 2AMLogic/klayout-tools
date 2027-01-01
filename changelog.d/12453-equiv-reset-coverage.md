- **`klt equiv` reports reset proof coverage for mapped sequential runs**
  (#12453). `reset_check.coverage` counts paired signals, non-input pairs,
  generated assertions and distinct assertions imported by the final SAT
  proof, including when the base case fails.
