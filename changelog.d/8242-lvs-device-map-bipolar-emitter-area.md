- **A `device_map` bipolar entry can now state its emitter geometry** (#8242).
  `reference.device_map` object entries with `kind: "bipolar"` accept an
  optional `emitter_area_um2` (square micrometres) and, with it,
  `emitter_perimeter_um`; the converted `Q` card carries `AE=`/`PE=` exactly
  as a curated sky130 `pnp_05v5` cell's does, so a layout BJT matches under
  the default full-parameter compare instead of reporting `AE = 0` against
  the extracted emitter area. Both keys are refused on any other `kind`, and
  a perimeter without an area is an application error (exit 1); an entry
  that states neither converts exactly as before.
