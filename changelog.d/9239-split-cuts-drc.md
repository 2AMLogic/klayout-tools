- **`klt place-and-route` checks `power.connects[].split_cuts` against the
  tech LEF and measures the gf180mcu PDN against the deck** (#9239).
  `-split_cuts {<layer> <width>}` was passed to OpenROAD verbatim, and on
  `pdngen` it turns the named layer's two adjacent via stacks into
  single-cut vias on a `<width>` pitch: a route of `gcd` on
  `gf180mcu_fd_sc_mcu9t5v0` with the ORFS `{Metal3 0.128}` tuning reported
  `route_drc_violation_count: 0` while `klt drc --deck gf180mcu` counted
  2,624 hits (`via2/via3.width.1`, `via2/via3.ongrid.1`,
  `metal2/3/4.ongrid.1`) on the PDN. Two additive, advisory checks now say
  so. A pitch precheck on every PDK reads each adjacent stack's
  `VIARULE ... GENERATE` cut and the `MANUFACTURINGGRID` from the loaded
  tech LEF (exact decimal arithmetic) and warns when the pitch is below the
  cut, off the grid, or could not be verified. On the gf180mcu 7T/9T 5 V
  libraries a completed route adds `power.split_cuts_drc`: the seven deck
  rules run on the merged GDS with per-rule counts, `violations` /
  `clean_partial` / `not_checked` (with a reason and a `null` count when
  nothing ran), replacing the static #7311 warning whenever a measurement
  exists. Nothing is refused; `status`, the exit code and
  `route_drc_violation_count` are unchanged.
