- **`klt lvs` reports `net.split` / `net.merged` and `device.unmerged_fingers` as what they are: classifications of unmatched objects, not a proved net merge/split or a named source device** (#10817).
  A `net.split` / `net.merged` entry's `description` now says it follows
  from the comparer's event pattern, and there is at most one entry per
  category per distinct net. Identity uses the compare scope, raw net name
  and circuit-local terminal and pin identifiers, so same-named nets and
  nets with identical displayed attachment strings keep an entry each.
  `category_counts` changes only for a repeated event for the same net.
  `device.unmerged_fingers` names a reference instance (`device.reference`)
  only when the fingers can be tied to exactly one reference candidate. After
  `options.flatten_layout` / `options.flatten_reference`, or when several
  fit, it is `null` and each unattributed reference keeps its own finding.
  `category_counts["device.unmatched"]` can rise, including when a reference
  was paired with a grouped layout finger and now receives its own entry.
  Verdict, `status` and severities are unchanged.
  Regenerate older reports containing affected findings before running
  `--check --rerun`, because descriptions and attribution fields can drift.
