- **`klt extract --parasitics` measures each conductor fragment against its
  own neighbourhood instead of the whole net and layer** (#9372, 2026-12-08;
  no `schema_version` change, no field added or removed, no extracted value
  moves). `_fragment_port_points_um` and `_fragment_port_groups_um` intersected
  every fragment with the net-wide landing regions and the layout-wide drawn
  layer, so the cost grew with fragments × (ports + drawn shapes) inside a
  net; on the `post_route_spef` extraction of a macro + filler top that was
  84% of the sampled time in `parasitics_compute`. Each lookup now runs the
  same boolean over only the polygons whose bounding box touches the
  fragment's, found through a per-region index (`_touching_region_index`) that
  is built once per region and shared across fragments, roles and nets. On a
  synthetic grid of 3,600 single-wire fragments with 18,000 landings the stage
  took 5.4 s before and 0.44 s after, growing as fragments^1.89 before and
  fragments^0.99 after. The real-run effect on `parasitics_compute` has not
  been measured yet.
