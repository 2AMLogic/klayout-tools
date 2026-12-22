- **`klt draw` refuses a GDS2-unencodable `params.dbu_um` before writing** (#10312).
  A finite `params.dbu_um` outside what the GDS2 `UNITS` record can carry (at
  least `1e-71` and below about `7.2e75`: the record stores the database unit in
  micrometres and in metres, and KLayout's writer silently zeroes a real below
  `1e-77` and asserts on `16**63` and above) used to reach the writer, so under
  `--format json` a stray `ERROR:` line preceded the error envelope and a
  truncated file replaced any existing output. GDS2 output -- by extension or
  through the writer's fallback for an unresolved name -- now fails validation
  with a single JSON error envelope naming `params.dbu_um`, exit status 1, empty
  stdout and the output path untouched. OASIS output and an omitted `dbu_um`
  are unchanged. `schema_version` stays at 1.
