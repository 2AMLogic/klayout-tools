- **`m4_grid_repair` no longer scales with the whole M4 layer per target**
  (#11644). The ASAP7 pass asked the merged M4 layer a difference, an
  `interacting` and a merge per target, and the whole V3, V4 and M4.pin
  layers a lookup per candidate, so on a large routed block it did not
  finish inside a 6600 s timeout. Each candidate is now judged from an
  index of the M4 (patches included), the merged cuts and the pin labels
  near its band, and the target scan cuts a polygon by sweeping its edges
  instead of a Region boolean per strip. Drawn geometry and report counts
  are unchanged. The pass also writes `m4_grid_repair found <n> targets`
  on the merge's log before its first repair, and its `still running` and
  `finished` lines carry `-- <done>/<n> targets`, so an interrupted run
  records the size of the job.
