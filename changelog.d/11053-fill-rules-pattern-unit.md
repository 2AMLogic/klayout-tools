- **`klt fill --rules` places a pattern unit of shapes on several fill
  layers as one tile** (#11053). Each `layers` entry filled every site of its
  own lattice, so a process whose fill is a fixed pattern across several
  layers (stripes alternating between two fill layers, say) could only
  overlap two entries on the same sites. A rules file may now carry a
  `patterns` array: each entry is a unit of rectangles (`members`, each a
  `fill_layer`, an `offset_um` and a `size_um`) repeated on a `pitch_um`
  lattice counted from the layout origin, with `levels` that carry the
  per-layer spacing, keep-out layers and `min_density` / `max_density` an
  ordinary entry has. A site takes the whole tile or none of it: one member
  kept out by a keep-out, a spacing violation, an exclusion box or the
  boundary rejects the tile there. Each level accounts for its pre-existing
  geometry and the clipped area of its members in every window they touch,
  and a tile whose summed addition would pass any level's maximum is skipped
  as a whole. A site is placed while any level with a minimum still lacks
  it; without minimums every eligible site is filled. `--layers` never splits
  a tile: a pattern runs when the filter names every drawing layer of its
  levels. A pattern that cannot repeat (a nonpositive pitch or size, a
  member outside its levels, a pitch at which same-layer replicas overlap,
  in micrometres or after rounding to the database grid) and
  a fill layer shared between a pattern and any other entry or level are
  refused before anything is written, as is an `enclosed_by` group naming a
  pattern level's fill layer. Levels take keep-out distances as entries do,
  and an entry's `spacing_to` naming a level's drawing layer holds in both
  directions. The report gains a `patterns` list with
  the pitch, the placement count, the members and a density entry per level.
  Built-in `--pdk` runs and the `layers` report entries are unchanged.
