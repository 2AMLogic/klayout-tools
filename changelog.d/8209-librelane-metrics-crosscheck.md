- `docs/design/metric-namespace.md` now says how `klt`'s
  `design__instance__count` differs in scope from LibreLane's metric of the
  same name, that `drc__error__count` is this repo's own family-shaped name
  absent from every upstream report, and quotes a real upstream corner
  qualifier. A new skip-gated `tests/test_librelane_metrics_crosscheck.py`
  checks the metric registry against the pinned LibreLane CI reports (names,
  units, value types) and renders the mapping table in
  `docs/design/librelane-corpora.md`, asserting the table equals its render
  (#8209).
