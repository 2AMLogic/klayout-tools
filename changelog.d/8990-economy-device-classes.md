- **`klt economy --device-classes` splits a top cell's bbox into device
  classes** (#8990). `--attribute` partitions a bbox into child instance
  bboxes, which is empty for a leaf, and `klt stats --per-layer` cannot say
  "MOS" or "resistor" because a device spans layers. With exactly one layer
  source — `--deck NAME`, a registered extraction deck, or
  `--device-class-map FILE`, a JSON map in the deck's own field names for a
  PDK without a curated deck — the report gains an additive `device_classes`
  block: disjoint `mos`, `resistor`, `capacitor`, `tap`, `routing` and
  `spacing` areas in µm² that sum to `bbox_area_um2` under the same
  `sums_to_total` contract as `attribution`. The layers come from the deck or
  the map only. Each class is carved out of what the earlier ones took
  (capacitor, resistor, MOS, tap, routing), so a conductor drawn over a
  device is the device and diffusion with no gate over it is `tap`; wells and
  implants are `spacing`. Text output prints the partition as a table with a
  total row. Without the flag the output is unchanged; no `schema_version`
  bump.
