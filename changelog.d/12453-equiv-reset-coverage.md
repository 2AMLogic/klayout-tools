- **`klt equiv` reports reset proof coverage for mapped sequential runs**
  (#12453). `reset_check.coverage` counts the paired signals, the pairs that
  are not inputs, and how many of those pairs the check asserts and the final
  SAT proof imports, including when the base case fails. Assertions in the
  design's own source are not counted.
