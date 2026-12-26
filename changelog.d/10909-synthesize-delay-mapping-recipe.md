- **`klt synthesize` documents a `synthesis.abc_script` that keeps a
  register's own feedback path one cell deep** (#10909; docs and test only,
  no JSON field is added, removed or renamed). Yosys's default Liberty
  script can share one gate between two complementary D inputs and hang an
  inverter on a register's own Q, and `constraints.clock_period_ns` does not
  steer it. "ABC mapping effort" in `docs/cli/synthesize.md` now shows the
  script (`strash; dch -f; map -p; buffer; upsize; dnsize; stime -p`), the
  request that selects it and the gf180mcu 7t5v0 netlists both mappings
  give, and states its limits: it replaces the whole Liberty script,
  `clock_period_ns` does not reach a custom script, it cannot name a path,
  and it left the second register's D with an inverter.
  `tests/test_synthesize_abc_delay_recipe.py` runs the documented request on
  real Yosys and skips without the gf180 liberty.
