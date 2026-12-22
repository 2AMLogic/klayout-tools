- **`klt draw` refuses an OASIS-unresolvable `params.dbu_um` before writing** (#10325).
  KLayout's OASIS writer stores the resolution -- database units per micron,
  `1 / dbu_um` -- in the START record, and its reader rejects anything below
  `1e-6` with `Invalid resolution of ...`. An explicit `params.dbu_um` above
  `1000000` (one metre) therefore produced a file that `klt draw` reported as
  written (exit 0) but that KLayout itself could not read back. OASIS output
  -- by extension, plain or gzip-compressed -- now fails validation with a
  single JSON error envelope naming `params.dbu_um`, exit status 1, empty
  stdout and the output path untouched. Units that round-trip today are
  unchanged, and GDS2 output is not held to this bound. `schema_version`
  stays at 1.
