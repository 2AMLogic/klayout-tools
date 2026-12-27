- `klt lef-abstract --obs-mode coarse` keeps lower-layer pins reachable
  (additive; `schema_version` unchanged). A routing layer's bounding
  rectangle used to bury every pin below it while the report came back
  clean. On every routing layer above a pin, the `PORT` grown by that
  layer's tech-LEF `WIDTH + SPACING` is now cut out of the rectangle, with a
  slot to the nearest outline edge on the topmost routing layer, and metal
  the layer draws inside an opening stays obstructed. Every `pins[]` entry
  gains `obs_covering_layers`, the higher layers whose `OBS` covers its
  `PORT` (reported in both modes), with a `warnings[]` entry per covered
  pin, per `coarse` opening that does not reach the outline edge, and per
  layer left closed for want of a usable `WIDTH + SPACING`. `detailed`
  geometry, `unroutable_pins`, `self_check` and the exit codes are
  unchanged. `klayout_tools.lef_header` layers gain `spacing_um`, read from
  the plain `SPACING <v> ;` statement only, and no longer take `width_um`
  from the `WIDTH` axis of a current-density table.
  [Issue #10902](https://github.com/2AMLogic/klayout-tools/issues/10902).
