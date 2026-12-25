- **`klt place-and-route` fills every row site beside a macro keep-out, so
  a tap cell and an end cap no longer sit one site apart under the
  blockage.** `tapcell` ignores a placement blockage: it cut each row that
  met the macro, put an end cap at the cut end and a tap cell one site to
  its left, and `filler_placement` -- which honors the blockage -- left that
  site, and the rest of the piece under the `macros[].halo`/`keepout`
  blockage, empty. Two gf180mcu cells one site (0.56 µm) apart leave 0.16 µm
  between their implants, so `klt drc --deck gf180mcu` reported
  `nplus.space.1`/`pplus.space.1` (123 on the reporter's chip) while the
  route read `status: "ok"` with `route_drc_violation_count: 0` and
  `warnings: []`. The `"route"` stage now destroys the blockages it wrote
  right before its `filler_placement` call and re-creates them, unchanged,
  right after, so the checkpoint and the DEF keep them and only fillers land
  under the blockage; a blockage the request did not write (a DEF
  floorplan's) is left alone. A macro-free request, or one whose macros
  declare neither `halo` nor `keepout`, keeps byte-identical route Tcl.
  Live on a 4-bit register beside a 22.4 x 25.2 µm macro with
  `keepout: 10`: 9 markers before, 0 after. (#10894)
