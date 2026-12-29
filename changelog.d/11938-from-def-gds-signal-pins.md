- **`klt place-and-route --from-def --gds` compares `SPECIALNETS` geometry
  only** (#11938). With a layer map that declares `NET` and `PIN` on separate
  lines, the DEF's top-level `PINS` (and, with a `BLOCKAGE` purpose,
  `BLOCKAGES`) were required of the committed GDS as if they were power-grid
  geometry, so a stream with signal pins on the pin datatype only reported
  `matches_def: false`.
