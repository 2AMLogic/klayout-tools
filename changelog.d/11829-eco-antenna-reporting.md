- **`klt place-and-route --eco` reports antenna state** (#11829). An `--eco`
  run reroutes but never checked antennas, so a caller buffering a long net
  had to merge the DEF and run `klt erc` to see whether it worked. The
  response now carries `eco.antenna_checks`: `check_antennas` on the unedited
  input (`before`) and on the repaired design (`after`), each with
  `antenna_violation_count`, `antenna_violations`,
  `antenna_violation_entry_count` and `antenna_report_path`, plus
  `new_violating_nets`, `fixed_violating_nets` and
  `persisting_violating_nets`. An unmeasured or unparseable check is `null`,
  never `0` or partial. A nonzero or unmeasured `after` count adds a warning;
  `status` and the exit code are unchanged. `--eco` still inserts no antenna
  diodes. Additive: no `schema_version` bump.
