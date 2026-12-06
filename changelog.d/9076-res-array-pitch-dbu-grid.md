- **`klt gen res_array` snaps a poly-body column pitch up to the layout dbu**
  (#9076). An on-dbu `length_um` with an off-dbu `spacing_um` (0.4995, 0.5005,
  1.0005, ...) used to put every column after the first on a half-dbu offset,
  and the per-edge stream rounding drew some unit bodies 1 dbu long or short
  (sky130A, `length_um: 2.001`, `spacing_um: 0.4995`, `num: 8`: widths
  `2.001, 2.002, 2.001, 2.0, ...` um) with only the generic grid warning to
  show for it. The unit pitch now rounds up to the output dbu for a request no
  `metal_level` landing grid governs, so every unit starts on the dbu grid and
  draws its `length_um` exactly; the drawn gap is never narrower than
  requested and under one dbu wider, `drc_hints.min_spacing_um` reports it and
  `drc_hints.notes` says why. An on-dbu `spacing_um` and `length_um` produce a
  byte-identical stream and report, and `metal_level` landing-grid pitches are
  unchanged. An off-dbu `length_um` (#9066) is still drawn with its own
  per-unit rounding, which `drc_hints.length_drawn` reports as before, but its
  column pitch now rounds up too: the gap it widens (`0.5` to `0.5005` for
  `length_um: 35.7125`) is named in `drc_hints.notes` and adds no generic grid
  warning beside the length's own, and which columns draw a different length
  can change with it.
