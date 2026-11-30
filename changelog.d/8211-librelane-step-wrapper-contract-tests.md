- **LibreLane step unit tests as contract tests for the `klt synthesize` and
  `klt place-and-route` wrappers** (#8211): `tests/test_librelane_step_wrappers.py`
  replays the pinned `librelane-step-unit-tests` cases at the
  request-translation boundary (a case's `config.json` keys mapped onto the
  `klt` request schema, the generated Yosys/OpenROAD script compared with the
  invocation LibreLane's own step Tcl emits), and
  `tests/test_librelane_step_wrappers_live.py` runs them for real against
  Yosys (`slow`) and OpenROAD (`live_openroad`). `docs/design/librelane-corpora.md`
  gains the per-step mapping table and the findings, including #8293
  (`place_pins` fails on a floorplan DEF whose signal pins are already
  placed) and #8295 (a relative `floorplan.def_path` resolves against the
  process cwd, not the request directory); each is pinned by a strict
  `xfail`. No `klt` behaviour changes; tests only.
