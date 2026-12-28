- **`klt fill --rules` takes an ordered list of fill sizes** (#11049). An
  entry's `fill_size_um` may be an array of `[width, length]` pairs,
  `[[0.20, 2.0], [0.10, 0.5]]`, tried in the order written, so the largest is
  listed first: where a rectangle does not fit, the next one is used, so fill
  near dense design can be thinner or shorter than fill in open areas. A
  later rectangle keeps `fill_gap_um` from the fill already chosen on each
  axis, never overlaps it, shares the lattice origin and counts toward the
  same `min_density` / `max_density` totals; every listed rectangle must fit
  `grid_um` with its gap, including after rounding to database units. With
  two fill layers, each size alternates destinations by its own lattice
  columns. Each layer's report keeps `fill_size_um` as the
  first listed rectangle and adds `fill_sizes_used`, the rectangles that
  added fill with their shape counts. With `enclosed_by` (#11066), each size's
  sites are filtered in turn. A number or a flat `[width, length]`
  is one size; a size list of the wrong shape, or a pitch too small for a
  listed rectangle, exits `1` with the error envelope. Beside sloped edges
  (a sloped `prBoundary` included), clearances and window areas are now
  decided exactly from the shapes as drawn, for one size too, so a rectangle
  that crossed a sloped edge or passed a density cap by rounding is no longer
  placed. Rectilinear keep-outs retain their spacing at the layout coordinate
  limits. Sloped-edge clearance uses the requested fractional distance.
