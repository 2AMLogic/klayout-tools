- **`klt extract --abstract-cells` binds a mixed substrate-layer LEF pin to the deck's substrate global per instance when its routing box reaches nothing routed** (#11003, no JSON field added or renamed, `schema_version` unchanged).
  A `--abstract-cell-lef` `PIN` with a substrate-layer `PORT` box beside a
  routing box (sky130 `tap_1`'s `VNB`, on `pwell` and `li1`) was left to the
  probe by #10972, since the routing box may reach a real net. An unwired
  tap's routing box meets only the cell's own strap, so each instance took an
  isolated net of its own, and `klt lvs` `power_connectivity` kept reporting
  `power.inconsistent_pin_net` on `VNB` for a block with two or more unwired
  taps. The pin is still probed, and keeps the net its routing box reaches
  when that net is named, has a device terminal or carries another pin. When
  it reaches nothing routed, the instance is bound to `vsubs`, the same as a
  logic cell's pin. Only the routing boxes decide the pin's net; the substrate
  box's probe stays as a non-landing candidate for the pad-join check. A label
  of the cell's own that names the pin still wins over the LEF.
  `abstracted_cells[].pin_count` and every other pin's connection are
  unchanged. The `bound ... substrate-role pin(s)` warning (#5632) counts the
  instances actually bound, so a cell type with wired and unwired instances
  is counted per instance. A bound instance's strap joins no extracted net
  and is reported in `dead_metal[]` like other in-cell wiring that carries no
  pin. See `docs/cli/extract.md`, "Mixed substrate pins".
