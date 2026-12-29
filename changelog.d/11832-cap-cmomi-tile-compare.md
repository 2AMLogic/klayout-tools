- **`klt lvs` compares `cap_cmomi` size by PCell tile count** (#11832,
  behaviour change on the `klayout` engine; `schema_version` unchanged). The
  extracted `w_um`/`l_um` are recognition-marker extents, so a cell
  instantiated with exactly the schematic's `w`/`l` reported
  `device.property`. A reference may now state either the PCell's `w`/`l` or
  the extracted extents. Each axis must draw the same number of tiles; a
  difference inside one tile is not checked and is disclosed as a
  `device.parameter_tile_matched` warning. Markers the PCell does not draw,
  and `cap_cmomf`, are compared by value as before.
  `options.compare_parameters` naming `cap_cmomi` overrides the tile rule.
