- **`klt place-and-route` reports routes across fully blocked GCell edges**
  (#10002). The route stage returns `route_blocked_gcell_overflow` when
  OpenROAD reports a directional edge with zero aggregate capacity across
  signal routing layers, including when `route_allow_congestion` is true.
  An individual layer's zero-capacity record remains ordinary congestion.
  The message names up to five affected nets. The new
  `congestion.global_route.blocked_gcell_segments` detail lists up to 20,
  distinguishes macro footprints from adjacent keep-out bands, and counts
  shared edges once in the total. The per-net overflow sums can overlap.
  `--resume` reruns the route stage for checkpoints that predate the check.
  This diagnostic works with the pinned OpenROAD 26Q3-1510-g6cb3f2b704.
  Issue #10002 remains open for the engine change that takes a legal detour
  on a previously failing design. The single retries for sky130-riscv-soc#37
  and sky130-npu#43 wait for a klt release carrying that routing change.
