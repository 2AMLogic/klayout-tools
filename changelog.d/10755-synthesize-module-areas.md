- **`klt synthesize` reports the area and cell count of each module** (#10755).
  The response's additive `modules` field has one row per module definition
  under the top — `{module, instances, area_um2, sequential_area_um2,
  instance_count}` — so the cost of a module, for example the one whose
  memory `memory_mapping` reports as lowered to logic, no longer has to be
  read from `<top>_stats.json` in the run directory. Every figure is for one
  instance of the module with its submodules included: the top module's row
  carries the report's own totals, and summing rows counts a submodule once
  per instantiation of each of its ancestors. `module` is spelled as
  `memory_mapping.modules[].module` spells it, so the two lists join by name.
  A blackbox (a declared macro, a `(* blackbox *)` module, a liberty cell)
  has no row. `sequential_area_um2` is `null` on every row when the Yosys
  build writes that field nowhere, as the top-level field is. Which cells a
  module's `stat` figure covers depends on the Yosys build — Yosys 0.67+
  includes submodules in it, Yosys 0.33 covers the module's own cells only
  and omits a wrapper's figure — so the scope is read off each run's stats
  document rather than its version string, and a figure whose scope the
  document cannot establish is `null`. The same reading corrects the
  top-level `area_um2`: on Yosys 0.33 a top module with cells of its own
  reported their area alone as the design's (`248.3712` for a `1828.9152`
  design in the captured case), while `instance_count` was already the
  hierarchy-wide count. Reports from earlier releases on such a build carry
  that own-cell figure. No `schema_version` bump. See `docs/cli/synthesize.md`,
  "`modules`: per-module area and cell counts".
