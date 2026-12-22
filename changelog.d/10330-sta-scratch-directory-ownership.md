- **`klt sta` owns its scratch directory for the whole run, so two runs
  started together can no longer execute or report each other's script,
  metrics and SDF** (#10330; additive -- no response field, file name or
  `schema_version` change). Every session's generated Tcl, OpenROAD metrics
  and SDF is named after the input stem and the corner, so two requests over
  one DEF in one directory -- a control and a variant differing only in
  `constraints` or `spef` -- wrote the same names. Run at once, each session
  executed whichever bytes were on disk when it started: the other request's
  script, or a splice of both, and reported its numbers under `status: "ok"`.
  A run now takes the shared output-directory lock before it creates
  `.klt/sta/` (or `--work-dir DIR`), and a second run on that directory, or
  on an ancestor or descendant of it, fails with `error.code`
  `outdir_locked`: exit `1`, empty stdout, nothing written. The same holds
  for `--check --rerun`, for `corners[]` requests and for two runs of the
  same request, and `klt synthesize` reports it as its own error. Runs made
  one after another are unchanged, and `--check --rerun` of an existing
  report still matches. See `docs/cli/sta.md`, "Output-directory ownership".
