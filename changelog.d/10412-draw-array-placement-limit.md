- **`klt draw` limits each shape array to 1,000,000 placements** (#10412).
  `shape[i].array.count` was bounded only by "positive integers", so a large
  `[nx, ny]` spent its time and memory on insertions before any error could
  be reported, whatever the pitch. `nx * ny` above 1,000,000 is now refused
  with an error naming `shape[i].array.count` and the limit, for rectangles
  and polygons alike. The limit is inclusive and applies per array. All
  array counts are checked before any geometry is drawn, so with
  `--format json` an oversized array gives one error envelope on stderr,
  empty stdout and exit status 1, and the output path is untouched. Arrays
  within the limit are unchanged: every placement, coincident ones at zero
  pitch included, is written and counted in `shape_count`. `schema_version`
  stays at 1.
