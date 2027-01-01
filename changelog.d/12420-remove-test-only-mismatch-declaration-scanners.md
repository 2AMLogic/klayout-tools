- **`klayout_tools.sim_mismatch_declarations` no longer has
  `scan_declared_params`, `scan_library_declared_params` or the `Visit`
  alias** (#12420). Nothing in `klt` called them: `klt sim` reads subcircuit
  parameter declarations through `collect()`, which walks each generated
  deck's regions (`deck_regions()`). Only tests used the two scanners, and
  `scan_declared_params` kept its own `.lib`/`.endl` tracking, so it could
  disagree with a run: for a netlist that opens with a bare `.lib` line, or
  with `.lib $X/foo tt`, and then defines `.subckt w a b mm_ok=1`, it
  returned nothing where `collect()` returns `{"w": {"mm_ok"}}`. Those tests
  now read declarations through `collect()`, with their expected values
  unchanged. No CLI, JSON or report output changes. Code outside this
  repository that imported either function should call `collect()` instead.
