- **`klt synthesize` verifies the pre-placement repair before publishing it**
  (#9773). A repaired export is written to `<top>_preplacement.v` only after it
  keeps every original instance and connection outside the repaired nets, adds
  only buffers and resized drivers on the violating nets, proves equivalent to
  the mapped netlist with `klt equiv`, and exports byte-identically at
  `-threads 1` and `-threads 2`. Any failure fails synthesis. The
  `preplacement_repair.verification` block reports each check beside the cell,
  area, arrival and slack deltas measured under the same STA inputs.
