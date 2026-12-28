- **`klt sta`, `klt place-and-route` and `klt synthesize` refuse a work
  directory whose path holds whitespace or a Tcl metacharacter before
  OpenROAD is launched, instead of failing inside the engine** (#11679;
  wording only -- no `schema_version` bump, no new response field). OpenROAD
  splices its script argument into Tcl source rather than opening it as a
  file, so a run whose generated `sta_<top>.tcl` sat under a path such as
  `checkout a b/` -- the default `.klt/sta/` beside such a request, or a
  `--work-dir` with a space -- exited with the raw Tcl diagnostic
  `wrong # args: should be "sta::include_file filename echo verbose"`; `;`
  (`cannot open`), `$` (`can't read "b": no such variable`), `[` (`Ambiguous
  command name`) and `\` failed the same way. Every caller of the shared
  `run_openroad` now raises its own error class before anything is spawned,
  naming the path and the characters: `could not launch openroad: the script
  path '/x/checkout a b/.klt/sta/sta_top.tcl' contains ' ', which OpenROAD
  re-evaluates as Tcl in its script argument; keep the run's files in a
  directory whose path has no whitespace or Tcl metacharacters (klt sta:
  --work-dir DIR; synthesize and place-and-route: request outputs.dir, as an
  absolute path when the request's own directory holds them)`, and retains a
  `launch_failed` invocation record with no `container_id`. The multicycle
  rerun script follows the same rule. Scripts `klt` names itself are no
  longer refused: `pnr_<top>_<stage>.tcl`, the route-SPEF/corner/ECO/
  macro-model scripts and `sta_<input stem>.tcl` percent-encode each
  metacharacter, and `%`, of the ``hdl_toplevel`` or input stem they are
  named after (`$` as `%24`, `\` as `%5C`, `%` as `%25`; `klt sta`'s metrics
  and SDF files keep the input stem as written), so a Yosys `$paramod\\...` top --
  whose P&R run failed the same way on a real engine before -- launches,
  while every ordinary name is byte-for-byte as before. The request's
  inputs may stay under
  the offending path: `klt sta request.json --work-dir /clean/dir` from a
  spaced request directory succeeds with the same timing results, the
  script's own `read_verilog`/`read_liberty`/... paths being quoted and the
  wrapper mounting them. Paths holding only `"`, `{`, `}`, `]`, `#`, `~` or
  non-ASCII space are unaffected, as are all space-free paths. A test that
  needs no OpenROAD install covers the refusal, the recorded argv and the
  `--work-dir` remedy. Left as before: the unconstrained-clock P&R
  `write_def` paths that bypass `tcl_literal` (`place_and_route_unconstrained.py`).
