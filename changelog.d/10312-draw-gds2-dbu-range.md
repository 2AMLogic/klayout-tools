- **`klt draw` validates both GDS2 unit fields before writing** (#10312).
  An explicit `params.dbu_um` must be encodable in both micrometres and
  metres. KLayout could previously write an incorrect unit or truncate an
  existing output file on exponent overflow. With `--format json`, an
  unencodable unit now produces one error envelope naming `params.dbu_um`
  on stderr, empty stdout and exit status 1. The output path is untouched.
