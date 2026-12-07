- **`klt place-and-route` minimum-area repair patches keep the parity of the
  edge they grow from** (#9260). A min-area patch's depth was
  `ceil(shortfall / span)` — an arbitrary integer — so whenever that came out
  odd against an even bbox edge the patch carried one odd coordinate, and
  `klt gen-compose`, which coarsens a block to a twice-as-coarse stream dbu
  only when every coordinate halves exactly, refused the whole block. The
  depth is now rounded up to the next even number of dbu in all four growth
  directions, so a patch's far edge keeps the parity of the edge it grows
  from. That covers the depth only: the patch's span along the polygon's own
  boundary is used as drawn, so a polygon whose boundary already carries an
  odd coordinate can still yield a patch edge the composer refuses (#9272).
  In a given growth direction a candidate's far edge is at most 1 dbu further
  out than before, and the rounded candidate still goes through the die-area
  and spacing gate. When the extra dbu makes a candidate unsafe the pass
  tries the next growth direction, so a patch can land on a different side
  than before; a violation is reported in `min_area_repair.unrepaired[]` only
  when every candidate fails. The `min_area_repair` response shape is
  unchanged.
