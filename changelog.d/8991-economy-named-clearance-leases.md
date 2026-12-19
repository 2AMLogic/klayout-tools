- **`klt economy --leases` judges a named clearance between two instances**
  (#8991, additive — `schema_version` unchanged, no `leases` key without the
  flag): the `--area-eff-*` bounds are whole-bbox, so a 90 um gap beside a
  6 um gap passes every one of them (a dead-margin cap cannot see an interior
  gap, a largest-empty-region cap must sit above every ordinary gap, and
  utilization averages the two). `--leases leases.json` loads
  `{"leases": [{"name", "between": [<instance>.<edge>, <instance>.<edge>],
  "min_um"?, "max_um"?}]}` and adds a `leases` block: one row per lease in
  file order with `measured_um` (the signed second-minus-first edge distance,
  taken in integer dbu), the echoed bounds and `pass`/`below_min`/`above_max`;
  the block `status` is `pass` only when every lease passes. A failing lease
  is a recorded verdict with exit `0`, like `budget` and `area_eff`; a
  malformed file or an unresolvable lease (unknown or ambiguous selector,
  mixed axes) is an error naming the lease. A selector is
  `<instance>.<edge>` against the `--attribute` child names (honouring
  `--flatten-wrappers`) or `bbox.<edge>`, and `--what-if` edits are judged on
  the hypothetical placement. See `docs/cli/economy.md`.
