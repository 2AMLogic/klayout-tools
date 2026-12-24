- **`klt economy` reports union utilization for selected placements in a
  declared boundary** (#10496, additive — `schema_version` unchanged, no
  `footprint_utilization` key without the flags): `utilization` is drawn
  area over the top-cell bbox and `cell_footprint` sums per-master boxes by
  instance count, so neither says what fraction of a reserved placement
  region the devices' footprints occupy. `--footprint-boundary X0,Y0,X1,Y1`
  (or `[left, bottom, right, top]`) declares that region in micrometres of
  top-cell coordinates, independently of the bbox, and the repeatable
  `--footprint-select` names the placements — every instance under the top
  cell at every nesting level, each array member on its own, with the names
  `--attribute` uses (`LEAF[1]`, `WRAP[0]/LEAF[2]`) or an `fnmatch` glob.
  The `footprint_utilization` block merges the selected bounding boxes
  (hierarchy and array-member transforms composed) and reports
  `union_area_um2`, `inside_area_um2`, `outside_area_um2` (selected
  footprint outside the boundary, even when only part is clipped),
  `utilization` (`inside / boundary_area_um2`) and one `placements[]` row
  per selection with its own `inside_um2`/`outside_um2`. On the issue's
  examples a 10 × 10 µm leaf in a 20 × 20 µm top reads drawn `0.005` beside
  footprint `0.25`, and the last two members of a rotated three-member array
  read `120` of `400 µm²` (`0.30`) with `30 µm²` outside a `[0,20]` boundary
  although the cell extends to x = 23 µm. One flag without the other, a
  blank selector or a boundary without positive area is a usage error
  (exit `2`); a selector matching nothing or a boundary no dbu box can hold
  is an error (exit `1`). `--what-if` edits are measured. See
  `docs/cli/economy.md`.
