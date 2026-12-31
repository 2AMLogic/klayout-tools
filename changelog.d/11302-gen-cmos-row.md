- **`klt gen cmos_row` generates a routed CMOS row from SPICE** (#11302). From
  a named MOS subcircuit it writes a reproducible GDS and a
  `klt.cmos_row.report/1` document (ports, width, diffusion breaks, S/D
  orientations and aligned gate pairs), both or neither, on sky130 and
  gf180mcu. See `docs/cli/gen-cmos-row.md`. A failed multi-file publication,
  here and in `klt signoff` records attestations, now restores the previous
  files themselves, keeping their hard links and modification times.
