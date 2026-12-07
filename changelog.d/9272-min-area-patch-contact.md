- **`klt place-and-route` minimum-area repair patches attach along the
  polygon's real edge on the side they grow from** (#9272). A patch's span
  was the bounding box of a one-database-unit probe's intersection with the
  polygon, so a 45-degree chamfer ending in a corner of that side pushed the
  span one dbu past the real edge at each end: an all-even chamfered met1
  polygon was repaired with `(200,19;468,181)`, reported `clean`, and `klt
  gen-compose` then refused the whole routed block at a stream dbu twice the
  source dbu, where every coordinate must halve exactly. In all four growth
  directions the span is now the longest run of the polygon's own boundary
  edges lying on that side; a run must meet the layer's minimum width, and a
  corner touch or a gap between runs contributes no contact length -- which
  also stops a patch from bridging a recess on the same side into a hole or
  from hanging off a single corner. Depth is still rounded up to even dbu (#9260).
  A candidate is still gated on die bounds, spacing and merged area, a
  violation no direction can repair safely is still reported in
  `min_area_repair.unrepaired[]`, and the `min_area_repair` response shape is
  unchanged.
