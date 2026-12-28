- **`klt sta --work-dir DIR` puts everything a run writes in a directory the
  caller picks, leaving the request's own directory untouched** (#10184;
  additive -- a new flag, no response field and no `schema_version` change).
  A run wrote its generated Tcl, OpenROAD metrics, per-invocation logs and any
  `sdf` into `.klt/sta/` next to the request file with no way to move them, so
  re-running a request kept in a frozen directory (committed, append-only
  evidence re-run as a control) created a `.klt/` tree there. `DIR` itself is
  used and created if missing, a relative `DIR` resolves from the current
  directory, and an empty one is a usage error (exit 2). The request's
  `def`/`verilog`/`spef` still resolve from the request file's directory, and
  omitting the flag keeps the `<request directory>/.klt/sta/` layout. The
  report keeps the existing `{path, scope}` contract, relative to the
  repository that contains the request: a `DIR` inside it yields
  `scope: "repo"` paths in `engine_log` (and each `corners[].engine_log`) that
  resolve on disk; any other `DIR` yields `{"path": null, "scope": "external"}`,
  with `engine_log.invocation_id` naming `DIR/openroad-logs/<invocation_id>/`.
  `--check REPORT --rerun --work-dir DIR` runs in `DIR` and its diff then
  ignores where the run's own outputs landed (`sdf.path`/`scope`,
  `provenance.derived_macro_lefs[].path`/`scope`), so a report committed from
  another directory still reads `match`; a plain `--check` creates nothing. See
  `docs/cli/sta.md`, "Scratch directory".
