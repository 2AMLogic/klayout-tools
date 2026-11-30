- sky130 `well_island` now snaps its tap ring, opening and well onto the
  manufacturing grid like `guard_ring` does, so an off-grid
  `ring_gap_offset_um` or inner dimension no longer emits `ongrid` DRC
  findings. Well isolation is checked against the snapped well, so a request
  whose unsnapped well sat exactly on the 1.27 µm `nwell.2` floor is now
  rejected with a `GenError` instead of writing a DRC-dirty layout (#8138).
