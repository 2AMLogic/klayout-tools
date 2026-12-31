- **`klt place-and-route` gives each halo'd macro its own PDN grid when one
  instance name is a prefix of another** (#12384). pdngen reads
  `define_pdn_grid -instances` as an unanchored regular expression, so the grid
  for `u_sub/u_mem` also claimed `u_sub/u_mem_b`, and the run failed with
  `PDN-0217: No grid found` when the shorter name came first in `macros[]`. The
  emitted selector is now regex-escaped and anchored, which also stops a `.` or
  other metacharacter in a name from matching a different instance. The
  `-instances` words in the generated floorplan Tcl change (`u_sram` becomes
  `^u_sram$`).
