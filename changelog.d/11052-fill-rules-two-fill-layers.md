- **`klt fill --rules` splits one drawing layer's fill over two fill layers**
  (#11052). A level whose fill is drawn on two masks could not be written in
  a rules file: each entry named one `fill_layer`, a drawing layer could
  appear once, and a second entry for it exited `1` with `--rules names
  drawing layer 1/0 twice`. An entry's `fill_layer` may now be a list of two
  pairs, `"fill_layer": [[1, 4], [1, 5]]`. The entry is one rule: its sites
  are selected once over the drawing geometry and the fill already on either
  destination, each at `spacing_um`, and the lattice columns then alternate
  between the two, an even column going to the first and an odd column to
  the second, counted from the lattice origin (the layout origin with
  `grid_um`, else the free area's lower-left corner). While that origin stays
  fixed a site keeps its destination when other sites are removed, and the
  same input gives the same split on every run; without `grid_um` an
  obstruction that moves the free area's corner can change it. `fill_gap_um`
  holds between every pair of new rectangles, whichever destination each
  goes to, as it does on one destination. Each
  window measures the union of the drawing layer and both destinations' fill,
  so fill already on the second destination counts toward the minimum, the
  maximum and a miss. The report gives `fill_layer` as the list of both
  names and adds `fill_counts`, the new shapes per destination with zero
  included, summing to `fill_shape_count`; the text table names both
  destinations and their counts. A list of one or three pairs, a pair named
  twice in one entry, and a destination another entry names in any role exit
  `1`. Single-destination rules keep their placement and fields, and gain
  `fill_counts` with the one destination. One refusal is new for every rule:
  a `grid_um` pitch that, rounded to the layout's database unit, falls below
  the rounded rectangle edge plus gap now exits `1` before writing, where it
  used to place rectangles closer than `fill_gap_um`. See `docs/cli/fill.md`.
