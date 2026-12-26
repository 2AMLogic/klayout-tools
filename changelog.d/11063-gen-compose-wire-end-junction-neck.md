- **`klt gen-compose` declines a leg that leaves a sub-minimum width neck where it meets same-net metal end-to-end** (#11063, 2026-12-24).
  A leg that starts where a same-net wire ends and leaves perpendicular to it -- a strap dropping onto the
  flat end of a rail another stage drew, or a later leg of the same request -- composed `routed: true`
  with `drc_hints.notes: []`, and only `klt drc` reported the two `met1.width.1` findings: both wire ends
  are flat, so the merged metal lacks its outer corner square and is `width x sqrt(2) / 2` wide across the
  junction (0.120um on sky130 met1 at 0.17um, under the rule's 0.14um). No spacing check reads that.
  `compose()` now runs the resolved deck's own `"width"` rule on a candidate's whole drawn footprint
  merged with the net's whole conductor -- the drawn geometry of the net's blocks and the legs already
  accepted for it, including those of other `connectivity[]` entries sharing its `net` label -- and
  declines the leg for a neck the merge adds (not one it only shortens), so a block pad that fills the
  corner keeps the leg:
  `routed: false`, with a `legs[].reason` naming the measured width, the rule id and the junction
  (`leaves a 0.12um-wide neck at (5, 0) where it meets ... 'met1.width.1'`). The rejection is climbable,
  so a net that did not name its own plane is tried on the plane above first and only a net that did
  (`connectivity[].layer_role`) is declined outright; a bundle net falls back to its other spanning-tree
  edges. Expect legs declined, or moved up a plane, where an earlier release drew the neck. A straight
  continuation from a flat end, a T, a corner drawn within one leg, and either wire run half a route
  width past the other are unchanged.
