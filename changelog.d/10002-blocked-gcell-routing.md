- **`klt place-and-route` names the nets the global router sent through fully
  blocked GCells and refuses that route** (#10002, 2026-12-20, additive —
  no existing field changes; one `route_allow_congestion` outcome changes):
  the route stage reads the `global_route -congestion_report_file` it already
  writes and isolates every record at `capacity: 0`, a GCell edge with no
  capacity on any signal routing layer, where no layer can host a wire.
  Macro interiors are the usual case. OpenROAD 26Q3-1510-g6cb3f2b704 charges
  such an edge a finite cost, so it routes nets straight through a macro when
  that is cheaper than the detour, and the overflow then reads like ordinary
  congestion. klt now reports it apart from that congestion:
  `congestion.global_route.blocked_gcell_segments` (new, also in the success
  response) carries `segment_count`, `overflow_sum`, `net_count` and the worst
  20 `nets` with each net's segment count, overflow and the macro footprints
  it crosses; `overflow_regions[]` entries gain `nets`, the nets the engine
  put on that GCell edge.
  - **Named diagnostic.** A route stage that fails with such segments in its
    report — `GRT-0116` above all — exits `1` with JSON error `code:
    "route_blocked_gcell_overflow"` and a message clause naming up to five of
    the nets with their segment counts and macros. A report with only
    ordinary overflow, or none, leaves the message and the absent `code` as
    before.
  - **`route_allow_congestion` cannot waive it (behavior change).** A
    `true` setting lets the engine continue past residual overflow, but a
    segment through a fully blocked GCell cannot be legalized by the detailed
    router, which shorts the macro obstruction instead. Such a run used to
    return `status: "ok"` with route DRC violations; it now fails the route
    stage with the same `code`, clause and `congestion` evidence. Ordinary
    overflow under `route_allow_congestion` is unchanged.
  - **Engine dependency.** This is a keep-out by refusal, not a reroute:
    nothing in the engine's Tcl interface raises the cost of a zero-capacity
    edge, and making the global router route around instead is an OpenROAD
    change (its two-dimensional maze must treat such an edge as impassable
    unless the net has a pin inside). Where a legal path is within the
    engine's search the engine already takes it — on the committed fixture a
    345 um fully blocked macro is routed around with zero DRC violations —
    and where it is not, the run now ends with `route_blocked_gcell_overflow`
    naming the nets to give a pin escape, a placement or a routing layer.
  - **Downstream handoff.** The diagnostic needs no OpenROAD version beyond
    the one klt pins. 2AMLogic/sky130-riscv-soc#37 and
    2AMLogic/sky130-npu#43 each pin the first `klt` release whose notes carry
    this entry and retry once: the retry either routes, or ends with this
    diagnostic naming the nets instead of a bare overflow count.
