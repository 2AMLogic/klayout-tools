- **`klt place-and-route` reports the tap cells inside a macro keep-out blockage**
  (#10925). A macro's `halo`/`keepout` `create_blockage` binds the placer only:
  `tapcell` reads neither field, so tap cells along the rows and the end caps at
  cut row ends can land inside it. The response now measures that off the DEF:
  additive `power.placed.tapcells_in_blockage` and `endcaps_in_blockage`, `0`
  only when measured as zero and `null` when the DEF or the master's LEF `SIZE`
  cannot give a footprint, plus one `warnings[]` entry naming both counts when
  either is nonzero. `status` and `power.placed.status` are unchanged, and so is
  placement; `library.tapcell.row_cut_halo` on both axes is the control that
  empties the band. The docs say so under "Macro keep-outs".
