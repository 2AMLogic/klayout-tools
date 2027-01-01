- `klt functional-verification --check` now detects edits to the cocotb
  entry module in new passing and failing reports. Runs put the bench
  directories ahead of the shell's `PYTHONPATH` and stop before building
  if a package or working-directory file shadows the selected module.
  Each simulator process must import the pinned file with the same bytes.
  Older reports still check their recorded inputs without requiring the
  module (#12505).
