- **`klt rescale` refuses an OASIS copy of a cell wider than OASIS can carry, before writing** (#10534).
  A rectangle 2,200,000,000 dbu wide at 0.001 µm, copied to `.oas` or
  `.oas.gz`, used to exit 0, replace the output and read back with other
  corners; an 8-dbu box at the int32 minimum came back as a stream KLayout
  cannot read. Each now exits 1 with one error envelope naming the cell on
  stderr, empty stdout and the output path untouched. The rule is
  `klt draw`'s (#10531), applied to every cell after the division by the
  factor, so a copy that lands within the limit is written, and GDS2 output
  is not affected. The same measurement now covers a polygon whose bounding
  box is too wide or tall for int32, which KLayout reports as an empty box
  once it is read from GDS2: `klt draw` on such a `base_gds` used to write
  an unreadable `.oas` with exit 0, and now refuses it with its usual
  message.
