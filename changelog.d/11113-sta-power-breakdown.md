- **`klt sta` reports what its power total consists of** (#11113). Every
  response and `corners[]` entry carries `power_breakdown_mw`: `internal`,
  `switching`, `leakage` and `total` in mW, from the same session as
  `estimated_power_mw`, plus the `by_group` split (sequential, combinational,
  clock, macro, pad). A report written before this field existed reads
  `drifted` under `--check --rerun` until it is regenerated.
