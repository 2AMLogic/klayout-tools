- **`klt place-and-route` straps can reach the die boundary**
  (#9946, additive — no `schema_version` bump). `request.power.straps[]`
  gains an opt-in `extend_to_boundary` boolean that appends
  `-extend_to_boundary` to that strap's `add_pdn_stripe` call, so the strap
  is drawn to the die bounds instead of stopping at the core and identical
  copies of a block abutted on a grid share one supply without a stitching
  step. A block that had to abut copies of itself was left as supply
  islands: the horizontal straps spanned the core's range, a core margin of
  zero was not available because `place_pins` needs it, and
  `klt lvs` reported `power_connectivity.status: "mismatch"`. The flag is
  per strap; omitting it or setting it `false` emits the same Tcl as before
  and leaves the preset geometry unchanged, and a non-boolean is refused
  with `request.power.straps[i].extend_to_boundary must be a boolean when
  given`. Measured on `sg13g2_stdcell` with OpenROAD
  `26Q3-1510-g6cb3f2b704` and IHP-Open-PDK v0.3.0 on a GCD tile with its
  signal pins on the die edges: with the opt-in on `TopMetal1` and
  `TopMetal2`, both `VDD` and `VSS` run the die's full width on `TopMetal2`
  and its full height on `TopMetal1` after `pdngen`'s trim pass, the route
  reports `route_drc_violation_count: 0` and `klt drc --deck sg13g2` is
  clean, and a 2 × 2 assembly of four abutted copies grades
  `power_connectivity.status: "match"` where the assembly built without the
  opt-in grades `"mismatch"` with four supply nets per rail. No response
  field changes. The other platforms' straps were not run with the flag.
  See `docs/cli/place-and-route.md`, "Reaching the die boundary".
