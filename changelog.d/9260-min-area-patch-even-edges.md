- **`klt place-and-route` minimum-area repair patches keep even dbu edges**
  (#9260). A min-area patch's depth was `ceil(shortfall / span)` — an
  arbitrary integer — so whenever that came out odd against an even bbox
  edge the patch carried one odd coordinate, and `klt gen-compose`, which
  coarsens a block to a twice-as-coarse stream dbu only when every
  coordinate halves exactly, refused the whole block. The depth is now
  rounded up to the next even number of dbu in all four growth directions,
  so a patch's far edge keeps the parity of the edge it grows from. Patch
  far edges in a merged GDS move by at most 1 dbu (outward); the rounded
  candidate still goes through the die-area and spacing gate, so a patch
  the extra dbu would make unsafe is reported in `min_area_repair
  .unrepaired[]` as before. The `min_area_repair` response shape is
  unchanged.
