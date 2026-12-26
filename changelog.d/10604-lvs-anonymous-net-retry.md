- **`klt lvs` no longer reports a false `mismatch` when two netlists number
  their anonymous nets differently** (#10604, 2026-12-23, additive — `klt lvs`
  `schema_version` unchanged; two new `mismatches[].category` values,
  `topology.anonymous_net_names_ignored` and `compare.retry_inconclusive`).
  Nets no label reached are named `$1`, `$2`, ... in extraction order, and
  KLayout's comparer uses equal names to break ties between identical units.
  When a compare mismatches and such a name occurs on both sides, `klt lvs`
  now compares once more with the anonymous nets of every circuit renamed. The
  existing retry for repeated pin labels runs first, unchanged, and a match
  there ends the compare. A match with anonymous nets renamed carries the new
  `severity: "warning"` entry; a real difference still reports `mismatch`.
  That compare is limited to `options.compare_timeout_s`, or by default to five
  times the time already spent comparing (at least 30 s). If it runs out of time,
  cannot start, or KLayout raises an error, the first result is reported with a
  `severity: "warning"` entry `compare.retry_inconclusive`, because that
  `mismatch` may come from the numbering alone. If the native process dies,
  the CLI reports the compare stage and exits 1 (#10590). A compare with a
  time limit no longer keeps running in the background when `klt` is killed. The retry for
  repeated pin labels (`PAD`, `PAD$1`) also no longer reports a confirmed
  `hints.same_nets` pair as `hints.rejected`, or a `null` `layout_id` /
  `reference_id` for the nets it renamed.
