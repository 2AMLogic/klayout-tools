- **`klt drc --engine curated --max-violations N` caps the serialized
  `violations[]` list** (#8215, 2026-11-30, additive — `klt drc`
  `schema_version` unchanged). The curated engine rejected the flag ("the
  curated report is bounded by its rule set"), which a per-vertex
  `*.ongrid.1` rule on a large via array disproves: 1,418,845 markers made a
  673 MB JSON envelope whose verdict-bearing fields were a few KB, so a
  failing dense run could not be recorded as checkable evidence. The
  klayout engine's #4464 contract now holds on both engines: `N` keeps the
  first `N` entries in the report's sort order, `0` is summary-only, and
  `violation_count`, `rule_counts`, `metrics.drc__error__count`, `status`
  (so exit `3` too), `coverage`, `source_cell_rollup` and `waived`/`waived_*`
  carry the true post-waiver totals. A capped report gains
  `violations_truncated: true` and `violations_serialized`; both are absent
  otherwise, and a run without the flag is byte-identical to before. The
  cap applies last — after waivers — and never to the `--negative-control`
  run or to `waived[]`. `--engine both` still rejects the flag, and
  `--check --rerun` does not replay it (the same as the klayout engine).
