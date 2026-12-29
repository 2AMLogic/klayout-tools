- **`klt gen-compose` `blocks[].orientation` accepts `rotate_90` and
  `rotate_270`** (#11831; additive, no `schema_version` bump). Both turn the
  block counterclockwise about its local origin before translation, so its
  `bbox_um` width and height swap; drawn geometry, `ports[]`,
  `navigable_regions` and `derived_ports` composed fields turn with it, and
  guard/collector rings are judged on their placed sides. `klt layout-plan`
  `device_groups[].orientation` accepts the same two values and
  `layout-plan-execute` lays a plan with such a group out from every group's
  placed footprint.
  `klt route` still rejects R90/R270 instances.
