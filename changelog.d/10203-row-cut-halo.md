- **`klt place-and-route` controls the row cut around a hard macro and no
  longer stays green when an end cap's well lands inside the macro.**
  `tapcell` cut every row at OpenROAD's own 2 µm, and on
  `gf180mcu_fd_sc_mcu9t5v0` the 2.93 µm N-well overhang of
  `gf180mcu_fd_sc_mcu9t5v0__endcap` put the end caps' wells 0.69–0.82 µm
  inside the macro outline, where `klt drc --deck gf180mcu` reports
  `nwell.space.1` and `nwell.enclosing.comp.1` while the route itself read
  `status: "ok"` with `route_drc_violation_count: 0`. New request field
  `library.tapcell.row_cut_halo` (`{"x_um", "y_um"}`, either omittable, in
  µm) is passed to `tapcell` as `-halo_width_x`/`-halo_width_y`; a gf180mcu
  9-track run with the library's own end cap and a `macros[]` entry now
  defaults to 4 µm in x (the 2.93 µm overhang plus the deck's 0.60 µm
  spacing, rounded up; OpenROAD snaps the cut outward), leaving y to
  OpenROAD. Other libraries, other end-cap masters, `endcap: null` and
  macro-free requests keep their previous Tcl. The response echoes the
  applied halo in `power.row_cut_halo_um`, adds the advisory
  `physical_only_well_overlap` block (the tap, end-cap and filler
  instances' N-well inside each macro footprint, measured on the merged
  GDS), and warns in `warnings[]` when an overlap is found. Live on a 4-bit
  register beside a 22.4 x 25.2 µm macro: 14 edge markers at the old cut,
  0 at the default. (#10203)
