- **`klt place-and-route` reports each macro pin edge against the routing
  tracks of the gap it faces, before routing.** When the wired pins that
  open into the gap between two macros, or between a macro and the die
  boundary, outnumber its tracks, the remaining nets go through the macro
  interiors and the route fails with `route_blocked_gcell_overflow`, one gap
  per attempt. The floorplan stage entry now carries `macro_pin_gaps`: per
  gap the pin-bearing edges (both for two facing macros, their pins summed),
  the LEF and wired pin counts, the gap in µm and in whole GCell rows or
  columns, and the free tracks on the layers that run along it. The track
  count is FastRoute's own capacity grid under the request's layer range and
  adjustments, so it includes the tracks lost to the power grid and to the
  top signal layer beside an obstructed macro. A gap with more wired pins
  than tracks adds a `warnings` entry that is also written to stderr when
  the floorplan stage finishes, so a `target_stage: "floorplan"` run finds
  it in seconds. On the stacked SRAM fixture: 64 wired pins across 15.435 µm,
  2 GCell rows, 62 tracks, warned; at 24 nets per bus 48 wired pins, no
  warning, and the route is clean. A pin edge 12 µm from the die boundary
  with 32 wired pins against 22 tracks warns the same way. When the route
  does fail, `congestion.global_route.blocked_gcell_segments` names the pin
  edge behind each net (`nets[].macro_pins`) and sums the blocked overflow
  per edge (`by_macro_edge`, over every blocked record), and the message
  names the worst edges. All fields are additive; no `schema_version` bump.
  The count is a pointer, not a routability proof: see "Macro pin gaps" in
  `docs/cli/place-and-route.md` for its limits. (#10486)
