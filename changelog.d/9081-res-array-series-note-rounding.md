- **`klt gen res_array` rounds the jumper lengths in its `series=true` note** (#9081, report text only).
  The per-joint overhead interpolated the raw layout float difference, so a reader saw
  `0.5004999999999997um in-row` next to a rounded `drc_hints.min_spacing_um`. Both the `in-row` and
  the `at a row fold` lengths now print like the report's other `um` values (`0.5005um`). The jumper
  geometry and the stored `length_um` are unchanged.
