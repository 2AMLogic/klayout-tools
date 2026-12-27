- `klt sim` now displays control characters as visible escapes in the unit rows
  of deck-list and command-list text reports: each unit's ID, status, exit code,
  duration, stdout path, diagnostics and missing outputs. This includes values
  that `--resume` reads from a deck unit's completion record. JSON reports
  preserve the original values. (#10525)
