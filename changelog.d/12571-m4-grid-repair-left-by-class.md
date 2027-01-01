- **`m4_grid_repair` says what kind of target it left** (#12571). On
  ASAP7 an M4 landing under a stacked V3/V4 whose centre is off the M4
  track, a wire carrying only a V3, and a target with a neighbour in its
  spacing ring all came back as the same `left` count. The additive
  `m4_grid_repair.left_by_class` object splits `left` into
  `v3_v4_stack`, `v3_only`, `neighbour_spacing` and `other`: each
  unrepaired merged M4 polygon is counted once, the counts add up to
  `left`, and a clean, repaired or skipped report carries all four as 0.
  Both the route stage and `--from-def` report it. The classes are read
  from the merged geometry only, and no repair decision, status, total or
  written GDS changes; no `schema_version` bump.
