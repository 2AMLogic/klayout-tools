- **`klt lvs` no longer reports a false `mismatch` when two netlists number
  their anonymous nets differently** (#10604, 2026-12-23, additive — `klt lvs`
  `schema_version` unchanged; one new `mismatches[].category` value
  `topology.anonymous_net_names_ignored`).
  Nets no label reached are named `$1`, `$2`, ... in extraction order, and
  KLayout's comparer uses equal names to break ties between identical units.
  When a compare mismatches and such a name occurs on both sides, `klt lvs`
  now compares once more with the anonymous nets of every circuit renamed. A
  match reached that way carries the new `severity: "warning"` entry; a real
  difference still reports `mismatch`. The second compare is limited to
  `options.compare_timeout_s`, or by default to five times the time already
  spent comparing (at least 5 s); if it runs out or fails inside KLayout, the
  first result is reported and a warning goes to stderr. The existing retry
  for repeated pin labels (`PAD`, `PAD$1`) also no longer reports a confirmed
  `hints.same_nets` pair as `hints.rejected`, or a `null` `layout_id` /
  `reference_id` for the nets it renamed.
