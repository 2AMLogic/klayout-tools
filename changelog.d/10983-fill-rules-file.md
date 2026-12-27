- **`klt fill --rules` fills any process from a user-supplied layer map**
  (#10983). `--pdk` knew only the fill layers of `sky130` and `gf180mcu`, so
  a drawing layer without a table entry exited `1`. `--rules <file>` takes a
  JSON file with one entry per drawing layer: its fill layer, spacing, fill
  size (a number or `[width, length]`), gap, an optional `grid_um` alignment
  pitch counted from the layout origin, keep-out marker layers and optional
  `min_density` / `max_density` targets. With a file `--pdk` is not
  required, and `--spacing`, `--fill-size`, `--fill-gap` and
  `--target-density` are refused since each would apply to every layer. Each
  tile counts its clipped area in every window it overlaps, so a maximum is
  never exceeded by added fill; a window already above it from drawn
  geometry, or one that cannot reach the minimum, is reported in the layer's
  new `misses` list with its window and the limit missed. A malformed or
  incomplete file exits `1` with the error envelope and names the entry or
  layer at fault; so does a file in which one entry names another's fill
  layer, since the entries are filled independently.
  Built-in runs keep their geometry, selection and JSON fields. One usage
  error changes: omitting `--pdk` or `--layers` without `--rules` now exits
  `1` with the error envelope instead of exiting `2`. No process data was
  added.
