- **`klt synthesize` runs Yosys from the request's repo root again on a
  native `yosys`, so a cwd-relative `$readmemh`/`$fopen` in user RTL
  resolves as documented** (#9249, 2026-12-07; no JSON field is added,
  removed or renamed): the #7010 ABC statistics-dump capture was staged for
  *every* constrained default-mapping run, and because ABC opens
  `stats.txt` in its own working directory that made `klt synthesize` spawn
  Yosys from the run directory (`cwd=<run dir>`) -- replacing the pre-#7010
  cwd rule on native engines, which never read the dump because their
  captured `<top>_abc.log` already carries the `stime` line. The gf180
  operator-probe golden test (`test_operator_probe_golden_real_yosys`) was
  the visible casualty (`Can not open file 'reference/tables/sinlog_table.hex'
  for $readmemh`). The shared planner (`plan_abc_stats_capture`, which
  serves both the top-level run and each arithmetic-candidate trial) now
  stages the capture only when the engine positively identifies itself as
  WASI: its own `yosys -V` line names the toolchain it was built with
  (`wasi-sdk` / `YoWASP`, captured live from the `yowasp-yosys`
  0.68.0.0.post1208 and 0.71.0.0.post1285 wheels; a native build names its
  host compiler instead). Anything else -- another `-V` line, a `yosys`
  that cannot be launched, times out or exits non-zero -- fails closed to
  native: Yosys's built-in script, `cwd=repo_root` for the top-level run
  (no `cwd` override for arithmetic trials), no `abc_stime_capture.script`,
  no `stats.txt`, and a leftover dump is never read. On a WASI engine the
  #7010 behaviour is unchanged (staged script, dump in the run directory,
  `timing.source == "abc_stime_stats_file"`). Known limitation, now stated
  in `docs/cli/synthesize.md`: a WASI engine still runs from the run
  directory, so a repo-root-relative `$readmemh` does not resolve there.
