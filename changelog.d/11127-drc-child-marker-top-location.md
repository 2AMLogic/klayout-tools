- **`klt drc --engine klayout` locates child-cell markers on the chip** (#11127).
  A deck in `run_mode=deep` reports most markers under a child cell, in that
  cell's frame. Such a violation now also carries `placement_count` and
  `top_bbox` (its `bbox` under one placement, in top-cell database units).
  Both are `null` when the location cannot be determined, including some
  deep-mode cell variants. No existing field or count changes; no
  `schema_version` bump.
