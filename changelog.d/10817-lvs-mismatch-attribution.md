- **`klt lvs` reports `net.split` / `net.merged` and `device.unmerged_fingers` as what they are: classifications of unmatched objects, not a proved net merge/split or a named source device** (#10817).
  A `net.split` / `net.merged` entry's `description` now says it follows
  from the comparer's event pattern, and there is at most one entry per
  category per distinct net. Identity is the net's attachment list
  (`net.*_structural_id`), not its name, so same-named nets of a flattened
  block keep an entry each; `category_counts` changes only for a net the
  comparer reported more than once (it reports each net once, so a real
  report's counts do not move).
  `device.unmerged_fingers` names a reference instance (`device.reference`)
  only when the fingers can be tied to exactly one unmatched reference
  device. After `options.flatten_layout` / `options.flatten_reference`, or
  when several fit, it is `null`: the description names no instance, and
  each fitting reference device keeps its own `device.unmatched` entry, so
  `category_counts["device.unmatched"]` can rise by the number of unnamed
  candidates. Verdict, `status` and severities are unchanged.
