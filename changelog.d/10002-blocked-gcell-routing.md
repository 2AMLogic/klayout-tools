- **`klt place-and-route` routes around fully blocked macro interiors**
  (#10002). When FastRoute crosses an edge with zero aggregate capacity,
  klt retries once with CUGR and verifies the chosen segments against an
  independent FastRoute capacity grid. The 69 × 552 µm sky130A regression
  now connects both pins with zero overflow and zero route DRC violations.
  Use the pinned OpenROAD `26Q3-1510-g6cb3f2b704`, the oldest verified
  build for the detour. For sky130-riscv-soc#37 and sky130-npu#43, use the
  package version in this release's PyPI pin for the single downstream retry.

  A die-spanning wall produces `route_blocked_gcell_overflow` with the
  affected net name, including with `route_allow_congestion`. The message
  names up to five nets. The `congestion.global_route.blocked_gcell_segments`
  detail lists up to 20 and counts shared edges once in the total.
  `--resume` replays route checkpoints that predate the checks.
