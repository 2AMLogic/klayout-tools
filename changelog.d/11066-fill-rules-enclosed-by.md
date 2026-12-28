- **`klt fill --rules` can tie one entry's fill to where another's landed**
  (#11066). Each entry placed its fill on its own lattice, so nothing let a
  via fill shape lie only where the fill on the levels above and below it
  enclosed it: in the reporter's invented stack, 20 of 841 via shapes were
  enclosed by both metal fills by 0.07 um and the rest were not, and the
  rules file had no key to ask for the dependency. An entry may now carry
  `enclosed_by`, a list of groups `{"fill_layer": [l, d], "margin_um": m,
  "drawn_layers": [[l, d], ...]}`: a fill rectangle of that entry is placed
  only where it lies inside every group by its margin, where a group is the
  union of the named fill layer's shapes (those already in the input and
  those its own entry places in the same run) and its optional drawn layers,
  merged first so abutting pieces enclose together. The margin is the
  Euclidean distance to the union's outline, sloped edges included, and a
  rectangle exactly at it qualifies. Enclosure filters the entry's existing lattice
  sites; spacing, gap, grid, keep-outs, `--exclude` and the density limits
  still apply, a refused rectangle adds no density, and a window left below
  `min_density` is reported in `misses` as before. Every entry a group names
  is filled before the entry that names it, whatever the file order, and the
  report's rows keep the file order. A group names one fill layer: of a producer with
  two (#11052) it takes only that destination, while a dependent with two
  shares out by lattice column the sites enclosure keeps. The per-layer JSON adds `enclosed_by`
  (one `{fill_layer, drawn_layers, margin_um}` object per group, `[]`
  without one); files without a group keep their geometry and report. A
  group naming a fill layer no entry fills, its own entry's, a cycle of
  groups, a malformed group, or `--layers` leaving out an entry a selected
  entry names, exits `1` with the error envelope and writes nothing.
