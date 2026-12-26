- **`klt sim` rejects unknown keys under `corners`** (#10709, validation
  tightened, no `schema_version` bump). Previously a misspelled axis such as
  `corners.temperature` could produce a passing result at the default 27 °C.
  Both dry runs and real runs now exit 1 before simulation, including with
  `corners.units`. Use `corners.temperature_c` for temperature sweeps and
  move any `corners.exclude` to the top level as `exclude`. Unknown top-level
  request keys still produce a dry-run warning.
